"""同人月先锁定项目提成，再逐岗核定普通人工及岗位内项目分额。"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.hr.services.payroll_crypto import open_payroll_payload
from apps.hr.services.project_payroll_costs import project_commission_references, project_commissions
from apps.pm.allocation_models import LaborAllocationBatch
from kit import money
from .allocations import (
    MAX_DESTINATIONS,
    _latest_cost,
    confirm_labor_allocation_batch,
    record_labor_allocation_batch,
    suggest_labor_allocation,
)
from .count_shares import ROLES, multi_memberships, project_basis
from .host_shares import live_projects
from .month_results import _month_end
from .operations import _required_text
from .projects import _number


GROUPS = {**ROLES, "HOST": ("HOST",)}
LABELS = {"PM": "项目负责人", "CONTROLLER": "场控", "CONTENT": "内容", "DEPT_MANAGER": "部门经理", "HOST": "主播"}


def role_groups(cost, memberships=None):
    """同一岗多个直播间或同职别岗位别名只组成一个成本池。未知分类交由经办人核对。"""
    codes = {role for _, role, _, _ in (multi_memberships(cost) if memberships is None else memberships)}
    groups = sorted(group for group, roles in GROUPS.items() if codes.intersection(roles))
    if codes.difference(role for roles in GROUPS.values() for role in roles):
        raise ValidationError("任期含未定分摊规则的岗位，请先核对项目人员及管理层分摊。")
    return groups


def role_basis(cost, group, departments, memberships):
    """每岗采用实际任期和项目。主播改按已确认实播去重秒数核定权重。"""
    projects, manual, periods, facts = project_basis(cost, group, departments, mixed=True, memberships=memberships)
    weights = {p.pk: "1" for p in projects}
    mode = "MANUAL" if manual else "COUNT"
    if group == "HOST":
        ids = live_projects(cost)
        if ids:
            if set(ids) - set(weights):
                raise ValidationError("主播实播与本月任期涉及的项目不一致，请先核对。")
            start = cost.period_month
            basis = {
                "method_code": "LIVE_TIME",
                "project_ids": ids,
                "destination_project_ids": ids,
                "date_from": start.isoformat(),
                "date_to": (_month_end(start) - timedelta(days=1)).isoformat(),
            }
            report = suggest_labor_allocation(employee_month_cost_id=cost.pk, period_month=start, basis=basis)
            if report["status"] != "READY":
                raise ValidationError("主播实播时段重叠或缺少有效时长，请先核对原单。")
            weights = {p["project_id"]: p["weight"] for p in report["weights"]}
            facts.append(report["digest"])
            mode = "LIVE"
        else:
            # 零实播仅在整月唯一项目上可以明确认领，其他情形仅允许该岗普通人工为零。
            mode = "MANUAL" if len(projects) == 1 and not manual else "ZERO_ONLY"
    return {
        "group": group,
        "label": LABELS[group],
        "mode": mode,
        "projects": [{"id": p.pk, "periods": [list(span) for span in periods[p.pk]],
                      "weight": weights.get(p.pk, "0")} for p in projects],
    }, facts


def structure(cost, departments):
    """依据摘要绑定所有岗位、任期、时长版本及已计薪提成来源编号。"""
    structs, facts = [], []
    memberships = multi_memberships(cost)
    for group in role_groups(cost, memberships):
        spec, records = role_basis(cost, group, departments if group == "DEPT_MANAGER" else [], memberships)
        structs.append(spec)
        facts.append(records)
    refs = project_commission_references(cost)
    project_ids = {row["id"] for spec in structs for row in spec["projects"]} | {ref[2] for ref in refs}
    if not 1 <= len(project_ids) <= MAX_DESTINATIONS:
        raise ValidationError("请核对承担项目数量和员工有效任期。")
    raw = [cost.pk, departments, structs, facts, refs]
    digest = sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
    return structs, project_ids, digest


def basis_has_changed(batch):
    """重新对照本版采用的完整原单范围，来源变化时月结提示复核。"""
    snap = batch.coverage_snapshot["multi_role_basis"]
    cost = batch.sources.select_related("employee_month_cost").get().employee_month_cost
    try:
        return structure(cost, snap["departments"])[2] != snap["digest"]
    except ValidationError:
        return True


def active_chain(cost):
    """从已有按项目或实播分摊切入时沿用原链，避免同一人成本重复采用。"""
    suffix = f"{cost.period_month:%Y%m}-{cost.employee_id}"
    normal, live = "WB-COUNT-" + suffix, "WB-LIVE-" + suffix
    existing = LaborAllocationBatch.objects.filter(batch_code__in=(normal, live)).order_by(
        "-confirmed_at", "-revision_no"
    )
    last = existing.filter(status_code="CONFIRMED").first() or existing.first()
    return last.batch_code if last else normal, last


def available(cost):
    """财务单独计入的利润提成先由既有成本交接剔除，剩下的项目提成只认工资原单。"""
    total = _latest_cost(cost, cost.period_month, None)
    direct, refs = project_commissions(cost)
    common = total - sum(direct.values())
    if common < 0:
        raise ValidationError("项目提成超出可分摊成本，请核对工资原单。")
    return total, direct, common


def weighted(amount, projects):
    """使用精确分数，向下取整分后按余数由大到小补分，同余按项目编号升序。"""
    weights = {p["id"]: Fraction(p["weight"]) for p in projects}
    denominator = sum(weights.values())
    units = int(amount * 100)
    values = {pk: units * w / denominator for pk, w in weights.items()}
    cents = {pk: v.numerator // v.denominator for pk, v in values.items()}
    order = sorted(values, key=lambda pk: (-(values[pk] - cents[pk]), pk))
    for pk in order[: units - sum(cents.values())]:
        cents[pk] += 1
    return {pk: Decimal(n).scaleb(-2) for pk, n in cents.items()}


def calculate(cost, structs, direct, common, entries):
    """只接收该月实际岗位与完整手填明细，禁止经办人移动直接归属的项目提成。"""
    if not isinstance(entries, dict) or entries.keys() != {s["group"] for s in structs}:
        raise ValidationError("请为本月每个实际岗位核定普通人工。")
    roles = []
    totals = defaultdict(lambda: Decimal("0.00"), direct)
    combined = Decimal(0)
    for spec in structs:
        row = entries[spec["group"]]
        manual = spec["mode"] == "MANUAL"
        if not isinstance(row, dict) or set(row) != ({"amount", "projects"} if manual else {"amount"}):
            raise ValidationError("请核对岗位金额和逐项目填写范围。")
        amount = _number(row["amount"], "岗位普通人工", 18, 2)
        combined += amount
        ids = {p["id"] for p in spec["projects"]}
        if spec["mode"] == "ZERO_ONLY":
            if amount:
                raise ValidationError("该主播岗无有效实播分母，须先核实来源或明确该岗普通人工为零。")
            amounts = dict.fromkeys(ids, Decimal(0))
        elif manual:
            amounts_in = row["projects"]
            if not isinstance(amounts_in, dict) or amounts_in.keys() != {str(pk) for pk in ids}:
                raise ValidationError("请按任期逐项确认本岗所有项目金额。")
            amounts = {pk: _number(amounts_in[str(pk)], "项目承担额", 18, 2) for pk in ids}
            if sum(amounts.values()) != amount:
                raise ValidationError("逐项目普通人工合计须等于该岗核定额。")
        else:
            amounts = weighted(amount, spec["projects"])
        for pk, val in amounts.items():
            totals[pk] += val
        roles.append(
            {
                **spec,
                "amount": money.fmt(amount),
                "projects": [{**p, "amount": money.fmt(amounts[p["id"]])} for p in spec["projects"]],
            }
        )
    if combined != common:
        raise ValidationError("各岗位普通人工之和须等于扣除项目提成后的余额。")
    if any(v < 0 for v in totals.values()):
        raise ValidationError("项目冲减后承担金额为负，请先核对工资与提成来源。")
    return {
        "roles": roles,
        "common": money.fmt(common),
        "projects": [
            {"id": pk, "commission": money.fmt(direct.get(pk, 0)), "amount": money.fmt(v)}
            for pk, v in sorted(totals.items())
        ],
    }


def frozen(batch):
    """历史岗位金额和任期由加密原单读取，不按当天分母重新计算。"""
    manifest = open_payroll_payload(
        batch.request_ciphertext,
        batch.key_version,
        purpose="pm-labor-batch",
        identity=[batch.batch_code, batch.revision_no],
    )
    return manifest.get("multi_role_record")


@transaction.atomic
def save(cost, calculation, digest, departments, prior, reason, actor):
    """同一版本链在一个事务中确认，月结每项目只消费一条金额行。"""
    reason = _required_text(reason, "分摊依据", 1000)
    code, latest = active_chain(cost)
    if latest and prior not in (latest.pk, latest.supersedes_id):
        raise ValidationError("已有更新的分摊版本，请刷新原单。")
    record = {
        **calculation,
        "basis": digest,
        "department_ids": departments,
        "reason": reason,
        "commission_references": [list(v) for v in project_commission_references(cost)],
    }
    if latest and prior == latest.pk and frozen(latest) == record:
        return latest
    source = {
        "employee_month_cost_id": cost.pk,
        "personnel_group_code": "MULTI",
        "basis_note": reason,
        "destinations": [
            {"project_id": p["id"], "method_code": "MANUAL", "allocated_amount": p["amount"]}
            for p in calculation["projects"]
        ],
    }
    batch = record_labor_allocation_batch(
        batch_code=code,
        period_month=cost.period_month,
        rule_version="WB-MULTI-V1",
        coverage_code="COMPANY",
        sources=[source],
        actor_id=actor,
        supersedes_id=prior,
        change_reason=reason if prior else None,
        multi_role_record=record,
    )
    if batch.status_code == "DRAFT":
        batch.coverage_snapshot = {
            **batch.coverage_snapshot,
            "multi_role_basis": {
                "digest": digest,
                "departments": departments,
                "has_host": any(row["group"] == "HOST" for row in calculation["roles"]),
            },
        }
        batch.save(update_fields=["coverage_snapshot"])
    return confirm_labor_allocation_batch(batch.pk, actor_id=actor)
