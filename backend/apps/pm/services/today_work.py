"""从项目组当前职责和已授权单据派生工作台待办，不复制异常状态或创建提醒流水。"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Exists, F, Max, OuterRef, Q
from django.utils import timezone

from apps.rbac.api.business import check_target
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from ..budget_api import budgets
from ..exception_declaration import RESOURCE
from ..live_declaration import SESSION
from ..models import BusinessDayReview, LiveSession, MonthlyMetric, ProjectException, Shift
from .board_progress import period_progress
from .business_days import active_live_sessions
from .exception_sources import active_members, can_read, member_label
from .month_results import _latest_confirmed
from .project_exceptions import allowed
from .project_overview import gsv_completion_percent


def urgency(due, today):
    """期限按本地业务日判断。今天和明天到期的执行单提前进入提醒。"""
    if due is None:
        return "待处理"
    if due < today:
        return "已逾期"
    if due == today:
        return "今日到期"
    if due == today + timedelta(days=1):
        return "明日到期"
    return "待执行"


def exception_rows(policy, managed, today):
    """执行人只跟进自己的单，项目负责人和经理可跟进所管项目的未关闭异常。"""
    user = policy.current_user()
    own = active_members().filter(employee__account=user).values("pk")
    rows = ProjectException.objects.filter(Q(project_id__in=managed) | Q(assignee_id__in=own)).exclude(
        status=ProjectException.Status.CLOSED).select_related("project", "assignee__employee")
    # 先确定允许查看的异常单，再汇总其最后办理时间。
    visible = policy.scope(RESOURCE, "view").filter(rows)
    for issue in visible.annotate(acted_at=Max("events__created_at")):
        if not can_read(policy, RESOURCE, issue, ("id", "project_id", "title", "status")):
            continue
        manager = issue.project_id in managed
        if not manager and not allowed(policy, issue, "feedback"):
            continue
        fields = policy.read_fields(RESOURCE, "view", issue)
        due = issue.due_on if fields.get("due_on") == "PLAIN" else None
        label = issue.get_status_display()
        handler = None
        if issue.status == ProjectException.Status.ASSIGNED:
            label = urgency(due, today)
            if fields.get("assignee_id") == fields.get("assignee_label") == "PLAIN" and issue.assignee_id:
                handler = member_label(policy, issue.assignee)
        elif issue.status == ProjectException.Status.IN_REVIEW:
            handler = "项目经理复盘"
            if allowed(policy, issue, "review"):
                handler = "待我复盘"
        else:
            handler = "项目负责人分派"
        name = None
        if fields.get("project_name") == "PLAIN" and can_read(policy, "pm.project", issue.project, ("name",)):
            name = issue.project.name
        yield dict(kind="exception", id=issue.pk, project_id=issue.project_id, project_name=name,
                   title=issue.title, state=label, owner=handler, due=due,
                   source_at=issue.acted_at if fields.get("created_at") == "PLAIN" else None)


def managed_shifts(policy, managed, now):
    """下播后仍没有关联实播的已发布班次才进入工作台，明确确认无实播的业务日除外。"""
    linked = active_live_sessions(LiveSession.objects.filter(planned_shift_id=OuterRef("pk")))
    no_live = BusinessDayReview.objects.filter(project_id=OuterRef("project_room__project_id"),
        business_date=OuterRef("business_date"), successor__isnull=True, invalidated_at__isnull=True,
        decision_code=BusinessDayReview.Decision.NO_LIVE)
    rows = Shift.objects.select_related("project_room__project", "project_version").filter(
        project_room__project_id__in=managed, status_code=Shift.Status.PUBLISHED, planned_end_at__lte=now
    ).filter(~Exists(linked), ~Exists(no_live))
    for shift in policy.scope("pm.shift", "view").filter(rows):
        project = shift.project_room.project
        owner = Ownership(department_id=project.department_id)
        historic = Ownership(department_id=shift.project_version.department_id) if shift.project_version_id else owner
        # 本人级实播读权不能断言整个班次没有回填。关联排班、项目与历史部门也各自核对。
        if not (can_read(policy, "pm.shift", shift, ("id","planned_end_at","shift_code","status_code","business_date","project_room_id"))
                and can_read(policy, "pm.project_room", shift.project_room, ("id","project_id"))
                and can_read(policy, "pm.project", project, ("id","name"))
                and all(can_read(policy, "pm.live_session", scope, ("planned_shift_id","status_code","revision_no"))
                        for scope in (owner, historic))):
            continue
        try:
            check_target(policy, "pm.live_session", project.department_id, dict.fromkeys(SESSION))
            may_fill = True
        except PolicyDenied:
            may_fill = False
        yield dict(kind="shift", id=shift.pk, project_id=project.pk, project_name=project.name,
                   title=f"{shift.business_date} · {shift.shift_code} 班未回填实播", state="待回填",
                   owner=managed[project.pk], source_at=None, business_date=shift.business_date,
                   ended_at=shift.planned_end_at, can_fill=may_fill)


def target_rows(policy, managed, today):
    """当月已确认 GSV 对有效月目标的进度，缺数、未确认或无目标时不报偏差。"""
    month = today.replace(day=1)
    targets = budgets().filter(project_id__in=managed, period_month=month, pk=F("effective_id"))
    targets = policy.scope("pm.monthly_target", "view").filter(targets)
    available = {row.project_id: row for row in targets if row.target_gsv and row.target_gsv > 0
        and can_read(policy, "pm.monthly_target", row, ("id","project_id","period_month","is_effective","target_gsv"))
        and can_read(policy, "pm.project", row.project, ("id","name"))}
    reports = _latest_confirmed(MonthlyMetric, ("project_id","period_month"), project_id__in=available, period_month=month)
    expected = Decimal(period_progress(month, month, today)["percent"])
    for row in policy.scope("pm.month_metric", "view").filter(reports.select_related("project_version")):
        if not can_read(policy, "pm.month_metric", row, ("id","project_id","period_month","final_gsv")):
            continue
        target = available[row.project_id]
        percent = gsv_completion_percent(row.final_gsv, target.target_gsv)
        if not (row.gsv_confirmation_note or "").strip() or percent is None or percent >= expected:
            continue
        # 填报时刻随来源摘要授权，缺少该字段时只显示工作台查询时刻。
        recorded = row.created_at if can_read(policy, "pm.month_metric", row, ("source_summary",)) else None
        yield dict(kind="target", id=row.pk, project_id=row.project_id, project_name=target.project.name,
                   title=f"确认 GSV 完成 {percent}% · 时间进度 {expected}%", state="目标偏差",
                   owner=managed[row.project_id], source_at=recorded)


def today_work(policy, sources):
    """同一快照读取有权查看的业务来源，以期限、品牌和单号稳定排序。"""
    now = timezone.now()
    today = timezone.localdate(now)
    leads = active_members().filter(employee__account=policy.current_user(), project_room__isnull=True,
                                    role_code__in=("PROJECT_LEAD", "MANAGER"))
    # 来源没有单独分派人的事项由当前管理成员跟进；不把班次主播误作经营填报人。
    managed = {p: "我负责跟进" for p in leads.values_list("project_id", flat=True)}
    records = []
    producers = {"exception": (exception_rows, today), "shift": (managed_shifts, now), "target": (target_rows, today)}
    for name in sources:
        producer, at = producers[name]
        try:
            records.extend(list(producer(policy, managed, at)))
        except PolicyDenied:
            continue
    priority = {"已逾期":0, "今日到期":1, "待复盘":2, "待分派":3, "明日到期":4}
    records.sort(key=lambda r:(priority.get(r["state"],5), str(r.get("due") or ""), r["project_id"], r["kind"], r["id"]))
    return now, records
