"""按确认方案选择直播间角色组的绩效，保留各候选及排除依据。"""

import hashlib
import json
from collections import defaultdict
from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.hr.models import MemberPlan, RecordStatus
from apps.hr.payroll_models import PayrollBatch, PayrollLine, PayrollRecord
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.performance import normalize_role_merge_policy
from apps.pm.models import ProjectRoom
from kit.money import fmt, sum_money


MAX_ROLE_GROUPS = 16
POLICY_FIELDS = {"policy_code", "policy_revision", "project_room_id", "mode", "role_codes"}
GROUP_FIELDS = POLICY_FIELDS | {"business_period_start", "business_period_end", "basis"}
CONFIRMED = RecordStatus.CONFIRMED


class RoleGroupError(ValidationError):
    """供工资界面显示的固定角色组校验错误。"""

    messages_by_code = {
        "role_group_invalid": "请核对方案角色组合、直播间、业绩期间及采用说明。",
        "role_group_overlap": "同一直播间的角色组合覆盖了重叠的角色与期间，请核对。",
        "role_group_missing": "角色组缺少当前可采用的已确认绩效，请核对所选方案角色的输入和结果。",
        "role_group_ambiguous": "角色组同一角色有多份当前绩效，请先核对来源范围。",
        "role_group_policy_conflict": "候选绩效所引用的方案角色组合不一致，请核对确认版本。",
        "role_group_consumed": "该范围的角色组或相关角色绩效已在其他工资批次确认，请核对原工资。",
        "role_group_manual": "已配置方案角色组的绩效须按完整角色组采用。",
        "role_group_preview_required": "请先预览并核对完整的角色组候选。",
        "role_group_changed": "角色组的候选绩效已有变化，请在新批次版本重新试算。",
        "role_group_correction_required": "互斥角色组须按整组核对差额，不能使用单项绩效补差。",
        "role_group_correction_invalid": "请核对已确认的原工资、互斥角色组及补差依据。",
        "role_group_correction_stale": "整组候选或入账基线已有变化，请重新预览补差。",
    }

    def __init__(self, code):
        super().__init__(self.messages_by_code[code], code=code)


def _period_day(value):
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            if day.isoformat() == value:
                return value
    raise RoleGroupError("role_group_invalid")


def _overlaps(first, second):
    return (
        first["project_room_id"] == second["project_room_id"]
        and first["business_period_start"] < second["business_period_end"]
        and second["business_period_start"] < first["business_period_end"]
        and bool(set(first["role_codes"]) & set(second["role_codes"]))
    )


def normalize_role_groups(groups):
    """保留互斥顺序，规范化工资请求用于重送和确认复算。"""
    if not isinstance(groups, (list, tuple)) or len(groups) > MAX_ROLE_GROUPS:
        raise RoleGroupError("role_group_invalid")
    normalized = []
    for group in groups:
        if type(group) is not dict or group.keys() != GROUP_FIELDS:
            raise RoleGroupError("role_group_invalid")
        try:
            policy = normalize_role_merge_policy({field: group[field] for field in POLICY_FIELDS})
        except ValidationError:
            raise RoleGroupError("role_group_invalid") from None
        start, end = (_period_day(group[field]) for field in ("business_period_start", "business_period_end"))
        basis = group["basis"]
        if start >= end or not isinstance(basis, str) or not 1 <= len(basis.strip()) <= 2000:
            raise RoleGroupError("role_group_invalid")
        facts = {**policy, "business_period_start": start, "business_period_end": end, "basis": basis.strip()}
        if any(_overlaps(facts, other) for other in normalized):
            raise RoleGroupError("role_group_overlap")
        normalized.append(facts)
    return sorted(normalized, key=lambda row: (
        row["project_room_id"], row["business_period_start"], row["business_period_end"], row["policy_code"], row["policy_revision"],
        row["role_codes"],
    ))


def role_group_project_ids(groups):
    """获取受组配置覆盖的项目，即使此时还缺某个角色的绩效。"""
    return ProjectRoom.objects.filter(pk__in={group["project_room_id"] for group in groups}).values_list("project_id", flat=True)


def _group_key(job, batch, group):
    identity = [job.pk, batch.period_month.isoformat(), group["project_room_id"], group["business_period_start"],
                group["business_period_end"], sorted(group["role_codes"])]
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def _item_scope(item):
    binding, source = item.member_plan, item.performance_input
    if binding is None or source is None or binding.scope_code != MemberPlan.Scope.ROOM:
        return None
    return {"project_room_id": binding.project_room_id, "business_period_start": source.business_period_start.isoformat(),
            "business_period_end": source.business_period_end.isoformat(), "role_codes": [binding.role_code]}


def _prior_performance_lines(job, batch):
    later_frozen = PayrollRecord.objects.filter(
        employment_id=OuterRef("payroll_record__employment_id"),
        batch__batch_code=OuterRef("payroll_record__batch__batch_code"),
        batch__revision_no__gt=OuterRef("payroll_record__batch__revision_no"),
        gross_confirmed_at__isnull=False,
    ).exclude(Q(status_code=RecordStatus.VOID) | Q(batch__status_code=RecordStatus.VOID))
    # 新草稿不能使已确认工资对其他批次失去防重作用。
    return PayrollLine.objects.filter(
        ~Exists(later_frozen), payroll_record__employment=job, payroll_record__batch__period_month=batch.period_month,
        payroll_record__gross_confirmed_at__isnull=False, performance_item_id__isnull=False,
    ).exclude(Q(payroll_record__batch__batch_code=batch.batch_code) | Q(payroll_record__status_code=RecordStatus.VOID)
              | Q(payroll_record__batch__status_code=RecordStatus.VOID)).select_related(
        "performance_item__member_plan", "performance_item__performance_input",
    )


def frozen_role_scope(line):
    """读取已采用角色组的非金额范围和策略标识。"""
    return line.source_snapshot.get("role_group")


def assert_manual_role_adoption_allowed(job, batch, item):
    """配置组不能绕过组采用，历史互斥排除角色也不能换批单独计入。"""
    if item.plan_version_id and item.plan_version.role_merge_policy is not None:
        raise RoleGroupError("role_group_manual")
    scope = _item_scope(item)
    if scope is not None:
        lines = _prior_performance_lines(job, batch).filter(source_snapshot__role_group__isnull=False)
        if any(_overlaps(scope, frozen_role_scope(line)) for line in lines):
            raise RoleGroupError("role_group_consumed")


def _current_candidates(job, batch, group):
    from apps.hr.services.performance_inputs import performance_sources_need_review

    current = PerformanceItem.objects.filter(status_code=CONFIRMED)
    newer_result = current.filter(item_key=OuterRef("item_key"), revision_no__gt=OuterRef("revision_no"))
    newer_input = PerformanceInput.objects.filter(
        status_code=CONFIRMED, input_key=OuterRef("performance_input__input_key"),
        revision_no__gt=OuterRef("performance_input__revision_no"),
    )
    return current.filter(
        ~Exists(newer_result), ~Exists(newer_input), ~performance_sources_need_review("performance_input_id"),
        employment=job, employee_id=job.employee_id, period_month=batch.period_month, category_code=PerformanceItem.Category.PROJECT_ROLE,
        member_plan__scope_code=MemberPlan.Scope.ROOM, member_plan__project_room_id=group["project_room_id"],
        member_plan__role_code__in=group["role_codes"], performance_input__status_code=CONFIRMED,
        performance_input__business_period_start=group["business_period_start"],
        performance_input__business_period_end=group["business_period_end"],
    ).select_related("member_plan", "plan_version", "performance_input")


def _complete_candidates(job, batch, group):
    by_role = defaultdict(list)
    for item in _current_candidates(job, batch, group):
        by_role[item.member_plan.role_code].append(item)
    if any(len(items) > 1 for items in by_role.values()):
        raise RoleGroupError("role_group_ambiguous")
    if set(by_role) != set(group["role_codes"]):
        raise RoleGroupError("role_group_missing")
    return {role: items[0] for role, items in by_role.items()}


def _adopt_group(job, batch, group, used_lines, *, candidates_by_role=None):
    from apps.hr.services.performance_results import get_performance_item_amounts, get_performance_item_snapshot

    policy = {key: group[key] for key in POLICY_FIELDS}
    by_role = _complete_candidates(job, batch, group) if candidates_by_role is None else candidates_by_role
    chosen = [by_role[role] for role in group["role_codes"]]
    for item in chosen:
        if (
            item.plan_version.role_merge_policy != policy
            or item.performance_input.member_plan_id != item.member_plan_id
            or item.member_plan.plan_version_id != item.plan_version_id
            or item.performance_input.plan_version_id != item.plan_version_id
            or get_performance_item_snapshot(item).get("plan_configuration_digest") != item.plan_version.configuration_digest
        ):
            raise RoleGroupError("role_group_policy_conflict")
    keys = {item.item_key for item in chosen}
    for line in used_lines:
        scope = frozen_role_scope(line) or _item_scope(line.performance_item)
        if line.performance_item.item_key in keys or scope is not None and _overlaps(group, scope):
            raise RoleGroupError("role_group_consumed")

    facts = {**group, "group_key": _group_key(job, batch, group), "rule_version": "PAYROLL_ROLE_GROUP_V1"}
    lines, candidates = [], []
    for position, item in enumerate(chosen):
        amount = get_performance_item_amounts(item).net_amount
        if amount is None:
            raise RoleGroupError("role_group_missing")
        selected = group["mode"] == "ADD" or position == 0
        role = item.member_plan.role_code
        candidates.append({
            "id": item.pk, "item_key": item.item_key, "revision_no": item.revision_no, "role_code": role,
            "label": f"{role} · #{item.pk} V{item.revision_no}", "amount": fmt(amount), "selected": selected,
            "exclusion_reason": None if selected else "互斥组优先采用排序更靠前的角色。",
        })
        if selected:
            public_scope = {key: value for key, value in facts.items() if key != "basis"}
            lines.append(("PERFORMANCE", amount, {"performance_item_id": item.pk},
                          {"result_revision": item.revision_no, "role_group": public_scope}, {}))
    return lines, {**facts, "role_merge_policy": policy, "candidates": candidates,
                   "adopted_amount": fmt(sum_money(line[1] for line in lines))}


def current_frozen_role_group(job, batch, frozen, *, minimum_policy_revision):
    """沿原互斥组的归属重核候选，允许共同确认的同组较新优先顺序。"""
    group, = normalize_role_groups([{field: frozen[field] for field in GROUP_FIELDS}])
    candidates = _complete_candidates(job, batch, group)
    policies = [item.plan_version.role_merge_policy for item in candidates.values()]
    try:
        policy = normalize_role_merge_policy(policies[0])
    except ValidationError:
        raise RoleGroupError("role_group_policy_conflict") from None
    if (
        policy is None or any(candidate != policy for candidate in policies)
        or policy["policy_code"] != group["policy_code"] or policy["project_room_id"] != group["project_room_id"]
        or policy["mode"] != "MUTEX" or set(policy["role_codes"]) != set(group["role_codes"])
        or policy["policy_revision"] < minimum_policy_revision
    ):
        raise RoleGroupError("role_group_policy_conflict")
    _, snapshot = _adopt_group(job, batch, {**group, **policy}, _prior_performance_lines(job, batch),
                              candidates_by_role=candidates)
    return snapshot


def resolve_role_groups(job, batch, groups):
    """重新读取整组候选，调用方写入时先锁项目和员工。"""
    if not groups:
        return [], []
    if batch.batch_kind_code != PayrollBatch.Kind.REGULAR:
        raise RoleGroupError("role_group_invalid")
    used_lines = list(_prior_performance_lines(job, batch))
    adopted_lines, snapshots = [], []
    for group in groups:
        lines, snapshot = _adopt_group(job, batch, group, used_lines)
        adopted_lines.extend(lines)
        snapshots.append(snapshot)
    return adopted_lines, snapshots


def role_group_preview_token(job, batch, snapshot):
    """绑定本次可复核候选和实际选择，不将工资金额放进令牌。"""
    payload = json.dumps([batch.pk, job.pk, snapshot], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return salted_hmac("mboss.hr.payroll-role-group-preview.v1", payload, algorithm="sha256").hexdigest()


def verify_role_group_preview(job, batch, snapshot, token):
    if token is not None and not constant_time_compare(role_group_preview_token(job, batch, snapshot), token):
        raise RoleGroupError("role_group_changed")


def assert_single_item_correction_allowed(line):
    group = frozen_role_scope(line)
    if group and group["mode"] == "MUTEX":
        raise RoleGroupError("role_group_correction_required")
