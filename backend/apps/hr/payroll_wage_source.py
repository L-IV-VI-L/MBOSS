"""工资结果按已确认明细复核当期采用的工资标准和分段核定值。"""
from django.db.models import Prefetch

from apps.infra.services.authorization_audit import record_read
from apps.rbac.services.policy import PolicyDenied
from .attendance_declaration import RESOURCE as ATTENDANCE
from .models import RecordStatus
from .payroll_input_models import WageStandardItem
from .services.payroll import payroll_line_details
from .wage_api import check_access, describe, visible
from .wage_declaration import RESOURCE
from .workbench_actions import payroll_roster_assignment


def can_read_units(policy, payroll):
    """出勤权限独立于工资标准；查原版出勤记录的记录范围、单位和两项数量。"""
    attendance = payroll.attendance_month
    if (not attendance or attendance.employee_id != payroll.employee_id
            or attendance.employment_id not in (None, payroll.employment_id)
            or attendance.period_month != payroll.batch.period_month or attendance.status_code != RecordStatus.CONFIRMED):
        return False
    try:
        fields = policy.read_fields(ATTENDANCE, "view", attendance)
    except PolicyDenied:
        return False
    return all(fields.get(key) == "PLAIN" for key in ("period_month", "unit_code", "required_units", "credited_units"))


def adopted_wages(policy, payroll, lines):
    """从冻结工资行指向的标准取分项。只查获准原版，分段金额取工资行当时的核定值。"""
    wage_lines = [line for line in lines if line.line_code == "ATTENDANCE" and line.wage_standard_id]
    if not wage_lines:
        return []
    try:
        current = payroll_roster_assignment(policy, payroll)
        check_access(policy, payroll.assignment, "view")
        check_access(policy, current, "view")
    except PolicyDenied:
        return []

    # 沿用员工详情的标准生效日归属，允许同一员工旧的员工级标准和本次任用的标准。
    ids = {line.wage_standard_id for line in wage_lines}
    sources = visible(policy, current).filter(pk__in=ids, status_code=RecordStatus.CONFIRMED).prefetch_related(
        Prefetch("items", queryset=WageStandardItem.objects.order_by("display_order", "pk")))
    standards = {standard.pk: standard for standard in sources}
    if not standards:
        return []
    period_fields = policy.read_fields("hr.payroll", "view", payroll)
    show_dates = all(period_fields.get(key) == "PLAIN" for key in ("business_period_start", "business_period_end"))
    show_units = can_read_units(policy, payroll)
    result = []
    for line in wage_lines:
        standard = standards.get(line.wage_standard_id)
        if standard is None:
            continue
        frozen = payroll_line_details(line)
        segment = {"line_no": line.line_no, "version": standard.version_no, "source_id": standard.pk,
                   "start": line.source_snapshot.get("from") if show_dates else None,
                   "end": line.source_snapshot.get("to") if show_dates else None,
                   "items": describe(standard)["items"], "amount": frozen["amount"],
                   "prorated_base": frozen.get("standard_amount"), "fixed_amount": frozen.get("fixed_amount")}
        if (show_units and line.source_snapshot.get("attendance_id") == payroll.attendance_month_id
                and all(frozen.get(key) is not None for key in ("required_units", "credited_units", "unit"))):
            segment["attendance"] = {key: frozen[key] for key in ("required_units", "credited_units", "unit")}
        result.append(segment)
    record_read(actor=policy.current_user(), resource=RESOURCE, action="view", target=current.pk)
    if any("attendance" in segment for segment in result):
        record_read(actor=policy.current_user(), resource=ATTENDANCE, action="view", target=payroll.attendance_month_id)
    return result
