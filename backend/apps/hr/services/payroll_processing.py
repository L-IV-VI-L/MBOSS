"""正式工资核算以业务月和任用作为稳定入口，回收现有的确认、修订及防重规则。"""
from calendar import monthrange
from datetime import date, timedelta
from django.core.exceptions import ValidationError
from apps.hr.attendance_models import AttendanceMonth
from apps.hr.models import RecordStatus
from apps.hr.payroll_input_models import SocialInput
from apps.hr.payroll_models import TaxInput
from .payroll import FeedbackSource, create_payroll_batch, prepare_payroll, record_tax_feedback


def whole_month(value):
    try:
        day = date.fromisoformat(value)
        if day.day != 1 or day.year == 9999:
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("工资所属月须为有效月份的月首。")
    return day


def source_ids(values):
    if not isinstance(values, list) or any(type(n) is not int or not 0 < n < 2**63 for n in values):
        raise ValidationError("请填写有效的来源记录编号。")
    if len(set(values)) != len(values):
        raise ValidationError("来源编号不可重复。")
    return values


def workbench_batch_code(job, month):
    return f"WB-{month:%Y%m}-{job.pk}"


def trial_for_assignment(assignment, month, data, actor_id, *, prior=None):
    """只在计薪起日所属部门办理，为单任用建立可独立修订的批次。"""
    job = assignment.employment
    first = max(job.hired_on, month)
    end = month + timedelta(days=monthrange(month.year, month.month)[1])
    if first >= end or job.left_on and job.left_on < month or not (
        assignment.valid_from <= first and (assignment.valid_to is None or first < assignment.valid_to)
    ):
        raise ValidationError("请选择工资期间开始时有效的任职。")
    attendance = AttendanceMonth.objects.filter(employee_id=job.employee_id, employment=job, period_month=month,
                                               status_code=RecordStatus.CONFIRMED).order_by("-revision_no").first()
    if attendance is None:
        raise ValidationError("本任用缺少已确认的月出勤。")
    merge_basis = data.get("performance_merge_basis", "")
    if not isinstance(merge_basis, str):
        raise ValidationError("绩效合并依据须为文本。")
    code = workbench_batch_code(job, month)
    if prior is not None and (prior.batch.batch_code != code or prior.batch.records.exclude(pk=prior.pk).exists()):
        raise ValidationError("请从该工资批次原办理入口按完整范围更正。")
    batch = create_payroll_batch(batch_code=code, period_month=month, business_period_start=month,
                                 business_period_end=end, supersedes_id=prior.batch_id if prior else None,
                                 change_reason=data.get("change_reason", ""), actor_id=actor_id)
    return prepare_payroll(batch_id=batch.pk, employment_id=job.pk, attendance_id=attendance.pk,
                           performance_ids=source_ids(data.get("performance_ids", [])),
                           adjustment_ids=source_ids(data.get("adjustment_ids", [])),
                           performance_merge_basis=merge_basis, actor_id=actor_id)


def latest_social(record):
    return SocialInput.objects.filter(employee_id=record.employee_id, period_month=record.batch.period_month,
                                      status_code=RecordStatus.CONFIRMED).order_by("-revision_no").first()


def latest_tax(record):
    return TaxInput.objects.filter(payroll_record=record, gross_fingerprint=record.gross_fingerprint,
                                   status_code=RecordStatus.CONFIRMED).order_by("-revision_no").first()


def enter_tax(record, data, actor_id):
    return record_tax_feedback(payroll_id=record.pk, gross_fingerprint=record.gross_fingerprint,
                               tax_amount=data["tax_amount"], source=FeedbackSource("FINANCE", data["source_record_key"], "1"),
                               actor_id=actor_id)
