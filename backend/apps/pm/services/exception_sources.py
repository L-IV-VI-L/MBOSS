"""经营异常可引用的原单和人员均在服务器按项目、月份、原始字段与范围解析。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.hr.models import Employment, RecordStatus
from apps.hr.workbench_actions import employee_names
from apps.rbac.api.business import related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from ..exception_declaration import COMMAND_FIELDS, RESOURCE
from ..models import ClientReceipt, Project, ProjectHealthRequest, ProjectMember, Shift


def month_value(value):
    """接收规范的 YYYY-MM，避免相同业务月有多种外部标识。"""
    try:
        month = date.fromisoformat(value + "-01")
        if month.strftime("%Y-%m") != value or not 1000 <= month.year <= 9998:
            raise ValueError
        return month
    except (TypeError, ValueError):
        raise ValidationError("请选择有效的归属月。") from None


def can_read(policy, resource, obj, fields):
    try:
        states = policy.read_fields(resource, "view", obj)
        return all(states.get(key) == "PLAIN" for key in fields)
    except PolicyDenied:
        return False


def project_for(policy, pk):
    return related(policy, "pm.project", Project.objects.all(), pk=pk)


def active_members(project=None):
    """业务办理发生在今天；查询过去月份不会恢复已经离职的人员或已经结束的职责。"""
    today = timezone.localdate()
    employed = Employment.objects.filter(status_code=RecordStatus.CONFIRMED, hired_on__lte=today).filter(
        Q(left_on__isnull=True) | Q(left_on__gte=today))
    rows = ProjectMember.objects.filter(status_code="CONFIRMED", valid_from__lte=today,
        employee__account__is_active=True, employee_id__in=employed.values("employee_id")).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=today)).select_related("employee__account")
    return rows.filter(project=project) if project is not None else rows


FEEDBACK_READ = ("id", "status", "revision", "title", "description", "project_id", "assignee_id", "note", "due_on")


def selectable_members(policy, issue):
    """候选有该异常的反馈办理权，并且分派人有权查看成员；姓名另走 HR 的任职字段投影。"""
    rows = policy.scope("pm.member", "view").filter(active_members(issue.project)).order_by("pk")
    selected, eligible = [], {}
    for row in rows:
        if not can_read(policy, "pm.member", row, ("project_id", "role_code")):
            continue
        account = row.employee.account
        if account.pk not in eligible:
            try:
                recipient = for_user(account)
                recipient.require_write_fields(RESOURCE, "feedback", issue, COMMAND_FIELDS["feedback"])
                eligible[account.pk] = can_read(recipient, RESOURCE, issue, FEEDBACK_READ)
            except PolicyDenied:
                eligible[account.pk] = False
        if eligible[account.pk]:
            selected.append(row)
    names = employee_names(policy, [row.employee_id for row in selected
                                   if can_read(policy, "pm.member", row, ("employee_id",))])
    return {row.pk: (row, member_label(policy, row, names)) for row in selected}


def member_label(policy, row, names=None):
    if not can_read(policy, "pm.member", row, ("project_id", "role_code")):
        return None
    label = f"{row.role_name_snapshot} · 成员 #{row.pk}"
    if can_read(policy, "pm.member", row, ("employee_id",)):
        people = names if names is not None else employee_names(policy, [row.employee_id])
        if name := people.get(row.employee_id):
            label = f"{name} · {row.role_name_snapshot}"
    return label


def leadership(project, user):
    rows = active_members(project).filter(employee__account=user, project_room__isnull=True,
                                          role_code__in=("PROJECT_LEAD", "MANAGER"))
    return {row.role_code: row for row in rows.order_by("pk")}


def source_date(source):
    return source.business_date if isinstance(source, Shift) else timezone.localdate(source.created_at)


def source_department(source):
    if isinstance(source, ClientReceipt):
        return source.delivery.result.project_version.department_id
    if isinstance(source, ProjectHealthRequest):
        return source.source_version.department_id
    return source.project_version.department_id if source.project_version_id else source.project_room.project.department_id


def source_label(source):
    if isinstance(source, Shift):
        label, kind = f"{source.business_date} · {source.shift_code} 班 #{source.pk}", "SHIFT"
    elif isinstance(source, ClientReceipt):
        label, kind = f"{source.delivery.period_month:%Y-%m} 客户月报 V{source.delivery.revision_no} · 异议 #{source.pk}", "RECEIPT"
    else:
        label, kind = f"{source_date(source)} · {source.get_proposed_code_display()}提报 #{source.pk}", "HEALTH"
    return {"id": source.pk, "type": kind, "label": label, "date": source_date(source)}


def source_month(source):
    """异议可能在次月收到，异常仍归原交付的结算月；分派期限从实际发现日起算。"""
    return source.delivery.period_month if isinstance(source, ClientReceipt) else source_date(source).replace(day=1)


SHIFT_FIELDS = ("id", "project_room_id", "business_date", "shift_code")
VERIFICATION_FIELDS = (*SHIFT_FIELDS, "status_code", "planned_start_at")


def source_info(policy, project, source):
    """来源拥有独立权限，异常单文本不自动授予班次或健康灯原单权限。"""
    if isinstance(source, Shift):
        if (not can_read(policy, "pm.shift", source, SHIFT_FIELDS)
                or not can_read(policy, "pm.project_room", source.project_room, ("project_id",))):
            return None
    elif isinstance(source, ClientReceipt):
        from .client_deliveries import can_open_report
        from ..client_delivery_declaration import RESOURCE as DELIVERY
        if not (can_read(policy, DELIVERY, source.delivery, ("receipt",)) and can_open_report(policy, source.delivery)):
            return None
    else:
        fields = ("health_request_id", "proposed_health_code", "health_proposed_at")
        if not (can_read(policy, "pm.project", project, fields) and
                can_read(policy, "pm.project", Ownership(department_id=source_department(source)), fields)):
            return None
    return source_label(source)


def visible_shift_options(policy, project, rows, department_allowed=None, fields=SHIFT_FIELDS):
    """先限制本人或部门行，再按全范围明读或逐行明读投影整月的真实班次。"""
    try:
        shifts = policy.scope("pm.shift", "view").filter(rows).order_by("business_date", "pk")
        rooms = policy.scope("pm.project_room", "view").filter(project.room_links.all())
        shifts = shifts.filter(project_room_id__in=rooms.values("pk"))
    except PolicyDenied:
        return []
    try:
        policy.require_query_fields("pm.shift", "view", fields)
        policy.require_query_fields("pm.project_room", "view", ("project_id",))
        plain = True
    except PolicyDenied:
        plain = False
    return [info for row in shifts if (not department_allowed or department_allowed(source_department(row)))
            and (plain or can_read(policy, "pm.shift", row, fields))
            and (info := source_label(row) if plain else source_info(policy, project, row))]


def source_rows(project, kind):
    if kind == "SHIFT":
        return Shift.objects.select_related("project_version", "project_room__project").filter(project_room__project=project)
    if kind == "HEALTH":
        return ProjectHealthRequest.objects.select_related("source_version").filter(project=project)
    if kind == "RECEIPT":
        return ClientReceipt.objects.select_related("delivery__result__project_version").filter(
            delivery__project=project, kind=ClientReceipt.Kind.DISPUTE)
    raise ValidationError("请选择日报班次或健康灯原单。")


def source_for(policy, project, kind, pk):
    source = source_rows(project, kind).filter(pk=pk).first()
    if not source or not source_info(policy, project, source):
        raise PolicyDenied("scope")
    return source


def sources_for_month(policy, project, month, department_allowed):
    last = month.replace(day=monthrange(month.year, month.month)[1])
    shifts = source_rows(project, "SHIFT").filter(business_date__range=(month, last))
    # 直接以本地月份的起止时刻查询，不依赖 MySQL 的命名时区表。
    start = timezone.make_aware(datetime.combine(month, time.min))
    end = timezone.make_aware(datetime.combine(last + timedelta(days=1), time.min))
    health = source_rows(project, "HEALTH").filter(created_at__gte=start, created_at__lt=end)
    return visible_shift_options(policy, project, shifts, department_allowed) + [
        info for row in health.order_by("pk") if department_allowed(source_department(row))
        and (info := source_info(policy, project, row))]


def verification_options(policy, issue):
    start = source_date(issue.source)
    now = timezone.now()
    shifts = source_rows(issue.project, "SHIFT").filter(
        business_date__range=(start, timezone.localdate(now)), planned_start_at__lte=now
    ).exclude(status_code=Shift.Status.CANCELLED)
    return visible_shift_options(policy, issue.project, shifts, fields=VERIFICATION_FIELDS)
