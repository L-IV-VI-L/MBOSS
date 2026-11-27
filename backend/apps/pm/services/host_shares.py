"""按主播实播核对月人工。全月单项目且无确认实播时，冻结经办人的决定。"""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.pm.models import LiveParticipant, ProjectMember
from .allocations import (_latest_cost, _source, confirm_labor_allocation_batch,
                          record_labor_allocation_batch, suggest_labor_allocation)
from .count_shares import _whole_period, basis_digest
from .live_fact_versions import with_current_live_participants
from .month_results import _month_end
from .operations import _required_text


def live_projects(cost):
    """从该员工全月的有效参与段取完整分母，包含其他部门的项目。"""
    start = cost.period_month
    rows = with_current_live_participants(LiveParticipant.objects.filter(employee_id=cost.employee_id,
        role_code="HOST", left_at__isnull=False, session__business_date__gte=start,
        session__business_date__lt=_month_end(start)))
    return sorted(set(rows.values_list("session__project_room__project_id", flat=True)))


def sole_host_membership(cost):
    """按有效任期、项目及直播间期间求交；同项目换直播间仍可连续覆盖整月。"""
    start, end = cost.period_month, _month_end(cost.period_month)
    rows = ProjectMember.objects.filter(employee_id=cost.employee_id, status_code="CONFIRMED",
        valid_from__lt=end).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start)
        ).select_related("project", "project_room").order_by("pk")
    projects, spans, facts = {}, [], []
    for row in rows:
        project, room = row.project, row.project_room
        left = max(start, row.valid_from, project.starts_on)
        right = min(end, row.valid_to or end)
        if project.ends_on and project.ends_on < end:
            right = min(right, project.ends_on + timedelta(days=1))
        if room:
            if room.status_code != "CONFIRMED":
                continue
            left, right = max(left, room.valid_from), min(right, room.valid_to or end)
        if left >= right:
            continue
        if row.role_code != "HOST":
            break
        projects[project.pk] = project
        spans.append((left, right))
        facts.append((row.pk, project.pk, left.isoformat(), right.isoformat()))
    else:
        if len(projects) == 1 and _whole_period(spans, start, end):
            project, = projects.values()
            return project.pk, basis_digest(cost, "HOST", [], [project], True, {}, facts)
    raise ValidationError("本月缺少已确认实播，且未核实为整月唯一项目主播。请核对任期、岗位和实播记录。")


def host_basis(cost):
    """优先采用已确认实播；只有全月唯一项目可进入零时长人工核对。"""
    ids = live_projects(cost)
    if ids:
        return ids, None
    pk, digest = sole_host_membership(cost)
    return [pk], digest


def review_host_share(cost, ids, membership_digest):
    """返回可复算的实播分摊明细，预览与正式记账复用同一套按分舍入。"""
    month = cost.period_month
    source = {"employee_month_cost_id":cost.pk, "personnel_group_code":"HOST",
              "basis_note":"按全月确认的主播实播时长", "destinations":[]}
    if membership_digest:
        amount = _latest_cost(cost, month, None)
        return source, {"mode":"MANUAL", "basis":membership_digest, "cost_amount":format(amount,".2f"),
                        "total_seconds":"0", "remainder":"0.00",
                        "projects":[{"id":ids[0], "seconds":"0", "amount":None}]}
    suggestion = suggest_labor_allocation(employee_month_cost_id=cost.pk, period_month=month, basis={
        "method_code":"LIVE_TIME", "date_from":month.isoformat(), "date_to":(_month_end(month)-timedelta(days=1)).isoformat(),
        "project_ids":ids, "destination_project_ids":ids})
    if suggestion["status"] != "READY":
        raise ValidationError("实播时长缺失或跨项目时段重叠，请先核对实播记录。")
    source["suggestion"] = {"basis":suggestion["basis"], "digest":suggestion["digest"]}
    _, totals, lines, _ = _source(source, month, None)
    return source, {"mode":"LIVE", "basis":suggestion["digest"], "cost_amount":format(totals["source_amount"],".2f"),
                    "total_seconds":suggestion["total_weight"], "remainder":format(totals["rounding_difference"],".2f"),
                    "projects":[{"id":fields["project_id"], "seconds":format(fields["numerator"],"f"),
                                 "amount":format(amounts["allocated_amount"],".2f")} for fields, amounts in lines]}


def save_host_share(cost, source, report, data, actor_id):
    """零时长只能明确选择全额计入或待分摊；理由与人工决定保存在同一版本。"""
    manual = report["mode"] == "MANUAL"
    reason = data.get("change_reason")
    ids = [p["id"] for p in report["projects"]]
    if manual:
        decision = data.get("decision")
        if decision not in ("ALLOCATE", "DEFER") or data.get("remainder_project_id") is not None:
            raise ValidationError("请明确选择计入项目或保留待分摊。")
        source["basis_note"] = _required_text(reason, "change_reason", 1000)
        if decision == "ALLOCATE":
            source["destinations"] = [{"project_id":ids[0], "method_code":"FULL"}]
    elif "decision" in data:
        raise ValidationError("已有确认实播，须按实际时长分摊。")
    elif data.get("remainder_project_id") is not None:
        if data["remainder_project_id"] not in ids:
            raise ValidationError("请选择本次分摊的尾差承担项目。")
        source["rounding_remainder_line"] = ids.index(data["remainder_project_id"]) + 1
    batch = record_labor_allocation_batch(batch_code=f"WB-LIVE-{cost.period_month:%Y%m}-{cost.employee_id}",
        period_month=cost.period_month, coverage_code="COMPANY",
        rule_version="WB-HOST-MANUAL-V1" if manual else "WB-LIVE-TIME-V1", sources=[source],
        actor_id=actor_id, supersedes_id=data.get("prior_batch_id"), change_reason=reason)
    if batch.rounding_difference:
        raise ValidationError("请选择承担尾差的项目后再确认。")
    if manual:
        snapshot = {"project_id":ids[0], "basis":report["basis"], "decision":decision}
        if batch.status_code == "DRAFT":
            batch.coverage_snapshot = {**batch.coverage_snapshot, "host_manual":snapshot}
            batch.save(update_fields=["coverage_snapshot"])
        elif batch.coverage_snapshot.get("host_manual") != snapshot:
            raise ValidationError("主播任期已变化，请引用当前版本重新核对。")
    return confirm_labor_allocation_batch(batch.pk, actor_id=actor_id)
