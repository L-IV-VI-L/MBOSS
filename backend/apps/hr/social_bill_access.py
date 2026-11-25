"""员工月度社保来源的读取边界。员工详情与工资结果共同复核任职及整月部门。"""
from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.infra.services.authorization_audit import record_read
from apps.rbac.services.policy import PolicyDenied
from .models import Assignment, PayrollBatch, RecordStatus, SocialInput
from .services.payroll_workbook import month_last
from .services.social_entry import describe_social_bill
from .wage_declaration import SOCIAL_RESOURCE
from .workbench_actions import roster_rows


def social_access(policy, row, action):
    policy.require_object(SOCIAL_RESOURCE, action, row)
    if policy.read_fields(SOCIAL_RESOURCE, "view", row)["bill"] != "PLAIN":
        raise PolicyDenied("field")
    if action in {"import", "create"}:
        policy.require_write_fields(SOCIAL_RESOURCE, action, row, ("bill",))


def can_see_social(policy, row):
    try:
        social_access(policy, row, "view")
        return True
    except PolicyDenied:
        return False


def employee_month_segments(employee_id, month):
    """整个人月的任职集合，包括转岗、离职和再入职。"""
    return Assignment.objects.filter(employment__employee_id=employee_id,
        employment__status_code=RecordStatus.CONFIRMED, status_code=RecordStatus.CONFIRMED,
        employment__hired_on__lte=month_last(month), valid_from__lte=month_last(month)).filter(
        Q(employment__left_on__gte=month) | Q(employment__left_on__isnull=True)).filter(
        Q(valid_to__gt=month) | Q(valid_to__isnull=True))


def month_segments(row, month):
    """从花名册按月办理时，所选任用须在账单月有效。"""
    segments = list(employee_month_segments(row.employment.employee_id, month))
    if not any(segment.employment_id == row.employment_id for segment in segments):
        raise ValidationError("所选任用在该月没有有效任职。")
    return segments


def require_segment_access(policy, segments, action):
    for segment in segments:
        policy.require_object("hr.employee", "view", segment)
        social_access(policy, segment, action)


def check_month(policy, row, month, action):
    social_access(policy, row, action)
    require_segment_access(policy, month_segments(row, month), action)


def payroll_social_bill(policy, payroll):
    """限定实发采用的来源。缺少对应任用或任一部门的明文权限时仍可返回原工资详情。"""
    if not payroll.social_input_id:
        return None
    try:
        if policy.read_fields("hr.employee", "view", payroll.assignment)["employee_id"] != "PLAIN":
            return None
        social_access(policy, payroll.assignment, "view")
        roster = (roster_rows("current") | roster_rows("left")).filter(employment_id=payroll.employment_id)
        current = policy.scope("hr.employee", "view").filter(roster).first()
        if current is None or policy.read_fields("hr.employee", "view", current)["employee_id"] != "PLAIN":
            return None
        month = payroll.batch.period_month
        left = current.employment.left_on
        if payroll.batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT and left and left < month:
            # 离职后补差沿用原工资任职；若同月已再入职，账单还涉及新任用的全部部门。
            social_access(policy, current, "view")
            require_segment_access(policy, employee_month_segments(payroll.employee_id, month), "view")
        else:
            check_month(policy, current, month, "view")
    except (PolicyDenied, ValidationError):
        return None

    # 同一员工可有多版已确认账单，只认工资冻结的外键、员工和所属月。
    bill = SocialInput.objects.filter(pk=payroll.social_input_id, employee_id=payroll.employee_id,
        period_month=payroll.batch.period_month, status_code=RecordStatus.CONFIRMED).prefetch_related("items").first()
    if bill is None:
        return None
    record_read(actor=policy.current_user(), resource=SOCIAL_RESOURCE, action="view", target=current.pk)
    return {"month": bill.period_month.strftime("%Y-%m"), **describe_social_bill(bill)}
