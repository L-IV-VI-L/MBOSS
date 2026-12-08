"""按项目数核对单名员工的月人工；月中变动由经办人逐项目填写金额。"""
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.hr.services.project_payroll_costs import project_commission_references, project_commissions
from apps.pm.models import Project, ProjectMember, ProjectVersion
from .allocations import (MAX_DESTINATIONS, _latest_cost, confirm_labor_allocation_batch,
                          record_labor_allocation_batch, whole_month_live_basis_changed)
from .month_results import _month_end
from .operations import _decimal, _required_text
from .project_lifecycle import _midnight
from kit.money import round_money


ROLES = {"PM":("PM", "PROJECT_LEAD"), "CONTROLLER":("CONTROL",), "CONTENT":("CONTENT",), "DEPT_MANAGER":("MANAGER",)}


def _whole_period(intervals, start, end):
    """合并同一项目不同直播间及连续任期，按无间断的覆盖判断是否整月负责。"""
    until = start
    for left, right in sorted(intervals):
        if left > until:
            return False
        until = max(until, right)
    return until >= end


def multi_memberships(cost):
    """取任期、项目及直播间共同有效的月份区间，排除已结束项目遗留的开放成员任期。"""
    start, end = cost.period_month, _month_end(cost.period_month)
    candidates = ProjectMember.objects.filter(employee_id=cost.employee_id, status_code="CONFIRMED",
        valid_from__lt=end).filter(Q(valid_to=None) | Q(valid_to__gt=start)).select_related("project","project_room")
    result = []
    for member in candidates.order_by("pk"):
        project, room = member.project, member.project_room
        left = max(start, member.valid_from, project.starts_on)
        right = min(end, member.valid_to or end)
        if project.ends_on and project.ends_on < end:
            right = min(right, project.ends_on + timedelta(days=1))
        if room:
            if room.status_code != "CONFIRMED":
                continue
            left, right = max(left, room.valid_from), min(right, room.valid_to or end)
        if left < right:
            result.append((project.pk, member.role_code, left, right))
    return result


def project_basis(cost, group, departments, *, mixed=False, memberships=None):
    """以业务月内确认的任期和项目历史期间确定分母，并标出需要逐笔确认的月份。"""
    start = cost.period_month
    end = _month_end(start)
    if memberships is None:
        memberships = list(ProjectMember.objects.filter(employee_id=cost.employee_id, status_code="CONFIRMED",
            valid_from__lt=end).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start))
            .values_list("project_id","role_code","valid_from","valid_to").order_by("pk"))
    role_codes = ("HOST",) if mixed and group == "HOST" else ROLES[group]
    selected = [row for row in memberships if row[1] in role_codes]
    if not selected or (not mixed and any(row[1] not in role_codes for row in memberships)):
        raise ValidationError("请先核对该员工当月的单一分摊岗位。")
    periods = {}
    for pk, _, left, right in selected:
        periods.setdefault(pk, []).append((max(start,left), min(end,right or end)))
    manager = group == "DEPT_MANAGER"
    if manager:
        # 同一项目转部门虽可多次出现在历史中，进入所选范围的项目只计一次。
        left, right = _midnight(start), _midnight(end)
        versions = ProjectVersion.timeline.filter(department_id__in=departments, project_status_code="ONGOING",
            effective_from_at__lt=right).filter(Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=left))
        windows = {}
        for pk, a, b in versions.values_list("project_id","effective_from_at","effective_to_at"):
            windows.setdefault(pk, []).append((max(left,a),min(right,b or right)))
    else:
        windows = periods
    # 月内参与过、月内开办过须在同一天重叠，才是本次可承担人工的项目。
    candidates = Project.objects.filter(pk__in=windows, starts_on__lt=end).filter(
        Q(ends_on__isnull=True) | Q(ends_on__gte=start)).order_by("pk")
    projects, ranges = [], {}
    manual = manager and any(not _whole_period(spans, start, end) for spans in periods.values())
    month_start, month_end = (_midnight(start), _midnight(end)) if manager else (start, end)
    for project in candidates:
        left = max(start, project.starts_on)
        right = min(end, project.ends_on + timedelta(days=1)) if project.ends_on and project.ends_on < end else end
        if manager:
            left, right = _midnight(left), _midnight(right)
        spans = [(max(a, left), min(b, right)) for a, b in windows[project.pk] if a < right and left < b]
        if spans:
            projects.append(project)
            ranges[project.pk] = sorted({(a.isoformat(), b.isoformat()) for a, b in spans})
            manual |= not _whole_period(spans, month_start, month_end)
    if not 1 <= len(projects) <= MAX_DESTINATIONS:
        raise ValidationError("请核对本月可分摊项目范围。")
    facts = [(pk,role,left.isoformat(),right.isoformat() if right else None) for pk,role,left,right in selected]
    return projects, manual, ranges, facts


def basis_digest(cost, group, departments, projects, manual, ranges, facts, commissions=None):
    """摘要只含影响分摊的业务事实，改品牌显示名称不会使月结失效。"""
    dates = [(p.pk,p.department_id,p.starts_on.isoformat(),str(p.ends_on)) for p in projects]
    basis = [cost.pk,group,departments,dates,manual,ranges,facts]
    if commissions is None:
        commissions = project_commission_references(cost)
    if commissions:
        basis.append(commissions)
    return sha256(json.dumps(basis,sort_keys=True).encode()).hexdigest()


def labor_basis_changed(batch):
    """沿用实播核对；按项目数的批次核回冻结范围，标记变更以便经办人复核。"""
    if "multi_role_basis" in batch.coverage_snapshot:
        from .multirole_shares import basis_has_changed
        return basis_has_changed(batch)
    manual_host = batch.coverage_snapshot.get("host_manual")
    if manual_host:
        from .host_shares import host_basis
        cost = batch.sources.select_related("employee_month_cost").get().employee_month_cost
        try:
            return host_basis(cost) != ([manual_host["project_id"]], manual_host["basis"])
        except ValidationError:
            return True
    basis = batch.coverage_snapshot.get("count_basis")
    if not basis:
        return whole_month_live_basis_changed(batch)
    source = batch.sources.select_related("employee_month_cost").get()
    cost, group = source.employee_month_cost, source.personnel_group_code
    try:
        parts = project_basis(cost,group,basis["department_ids"])
    except ValidationError:
        return True
    return basis_digest(cost,group,basis["department_ids"],*parts) != basis["digest"]


def review(cost, group, departments, projects, manual, ranges, facts):
    """金额均来自已确认人员成本；落分尾差由经办人选择去向。"""
    total = _latest_cost(cost,cost.period_month,None)
    direct, sources = project_commissions(cost)
    if direct.keys() - {p.pk for p in projects}:
        raise ValidationError("已计薪提成涉及本次项目范围外的原单，请先核对项目归属。")
    common = total - sum(direct.values())
    if common < 0:
        raise ValidationError("项目提成合计超过本版人员成本，请核对工资来源。")
    unit = round_money(common / len(projects))
    remainder = common - unit * len(projects)
    adjustment = Decimal("0.01").copy_sign(remainder)
    result = {"cost_id":cost.pk, "period_month":cost.period_month.isoformat()[:7], "cost_amount":format(total,".2f"),
        "personnel_group_code":group, "department_ids":departments,"manual":manual,
        "tail_count":int(abs(remainder)*100) if not manual else 0,
        "adjusted_unit":format(unit+adjustment,".2f") if not manual and remainder else None,
        "projects":[], "remainder":format(remainder,".2f") if not manual else "0.00"}
    for project in projects:
        project_amount = direct.get(project.pk, Decimal("0.00"))
        suggested = unit + project_amount
        row = {"id":project.pk,"name":project.name,"periods":ranges[project.pk],"suggested":None if manual else format(suggested,".2f")}
        if sources:
            row.update(commission=format(project_amount,".2f"),
                       adjusted=format(suggested + adjustment,".2f") if remainder and not manual else None)
        result["projects"].append(row)
    if sources:
        result["noncommission_cost"] = format(common, ".2f")
    result["basis"] = basis_digest(cost,group,departments,projects,manual,ranges,facts,sources)
    return result


def save_count_share(cost, data, report, actor):
    """重算结果、逐项目确认和原因一起冻结；同一成本月与既有实播批次共用防重校验。"""
    if data.get("basis") != report["basis"]:
        raise ValidationError("分摊依据已变动，请重新核对。")
    note = _required_text(data.get("change_reason"),"change_reason",1000)
    lines = data.get("lines")
    ids = [p["id"] for p in report["projects"]]
    if not isinstance(lines,list) or len(lines)!=len(ids) or any(not isinstance(i,dict) or
            type(i.get("project_id")) is not int for i in lines) or sorted(i["project_id"] for i in lines)!=ids:
        raise ValidationError("须逐项确认完整项目范围。")
    group = report["personnel_group_code"]
    if report["manual"]:
        if any(set(i)!={"project_id","amount"} for i in lines) or data.get("cent_projects"):
            raise ValidationError("请逐项核对金额。")
        destinations = []
        direct = {p['id']: Decimal(p.get('commission', '0')) for p in report['projects']}
        for line in sorted(lines,key=lambda i:i["project_id"]):
            amount = _decimal(line["amount"],"amount",18,2)
            if amount is None or amount < 0:
                raise ValidationError("项目承担金额须为非负金额。")
            if amount < direct[line['project_id']]:
                raise ValidationError("项目承担金额须包含本项目已计薪提成。")
            destinations.append({"project_id":line["project_id"],"method_code":"MANUAL","allocated_amount":format(amount,".2f")})
        if sum(Decimal(i["allocated_amount"]) for i in destinations) != Decimal(report["cost_amount"]):
            raise ValidationError("逐项金额合计须与已确认人员成本一致。")
    else:
        if any(set(i)!={"project_id"} for i in lines):
            raise ValidationError("整月均摊请确认各项目。")
        method = "DEPT_PROJECT_COUNT" if group=="DEPT_MANAGER" else "PROJECT_COUNT"
        destinations = [{"project_id":pk,"method_code":method,"numerator":"1","denominator":str(len(ids))} for pk in ids]
    source = {"employee_month_cost_id":cost.pk,"personnel_group_code":group,"basis_note":note,
        "eligible_project_count":len(ids),"destinations":destinations}
    cents = data.get("cent_projects", [])
    if not isinstance(cents,list) or len(cents)!=report["tail_count"] or any(type(pk) is not int or pk not in ids for pk in cents) or len(set(cents)) != len(cents):
        raise ValidationError("请选择本次舍入尾差承担项目。")
    if "noncommission_cost" in report and not report["manual"]:
        # 比例只适用于非提成部分。先落分该部分，再加独属本项目的工资明细。
        source["destinations"] = [{"project_id":p["id"], "method_code":method,
            "allocated_amount":p["adjusted"] if p["id"] in cents else p["suggested"],
            "basis_note":"本项目实际提成加其余人员成本均摊"} for p in report["projects"]]
    elif cents:
        source["rounding_cent_lines"] = sorted(ids.index(pk)+1 for pk in cents)
    batch = record_labor_allocation_batch(batch_code=f"WB-COUNT-{cost.period_month:%Y%m}-{cost.employee_id}",
        period_month=cost.period_month,rule_version="WB-PROJECT-COUNT-V1",coverage_code="COMPANY",sources=[source],
        actor_id=actor,supersedes_id=data.get("prior_batch_id"),change_reason=note if data.get("prior_batch_id") else None)
    if batch.status_code == "DRAFT":
        # 固定当月实际采用的部门与期间。授权后的历史核对无需用今日部门或任期倒推。
        batch.coverage_snapshot = {**batch.coverage_snapshot, "count_basis":{"digest":report["basis"],
            "department_ids":report["department_ids"],"manual":report["manual"],
            "periods":{str(p["id"]):p["periods"] for p in report["projects"]}}}
        if "noncommission_cost" in report:
            # 只持久化原单编号。员工金额沿工资原单和加密的成本分摊行回查。
            batch.coverage_snapshot["count_basis"]["commission_lines"] = project_commission_references(cost)
        batch.save(update_fields=["coverage_snapshot"])
    elif batch.coverage_snapshot.get("count_basis", {}).get("digest") != report["basis"]:
        raise ValidationError("项目依据已变化，请引用当前批次办理更正。")
    return confirm_labor_allocation_batch(batch.pk,actor_id=actor)
