"""正式台账手工登记计薪单位，重新采用旧版的证据时沿用原出勤服务的校验。"""
from calendar import monthrange
from django.core.exceptions import ValidationError

from apps.hr.attendance_models import AttendanceMonth
from .attendance import AttendanceEvidenceInput, AttendanceSource, record_attendance_month


def enrolled_in_month(assignment, month):
    """所选任职必须与归属月、任用在职期间有交集。"""
    last = month.replace(day=monthrange(month.year, month.month)[1])
    job = assignment.employment
    first = max(month, assignment.valid_from, job.hired_on)
    if first > min(last, job.left_on or last) or (assignment.valid_to is not None and assignment.valid_to <= first):
        raise ValidationError("请选择所属月份内的有效任职。")


def record_workbench_attendance(job, month, data, actor_id, prior=None):
    """同任用、月份及前版的同内容重送复用既有版本；修订必须引用被更正的原单。"""
    if data["unit_code"] not in (AttendanceMonth.Unit.DAY, AttendanceMonth.Unit.HOUR, AttendanceMonth.Unit.SESSION):
        raise ValidationError("请选择日、小时或场。")
    if data["required_units"] is None or not isinstance(data["source_reference"], str) or not data["source_reference"].strip():
        raise ValidationError("请填写应出勤与出勤依据。")
    if prior and (not isinstance(data["adjustment_reason"], str) or not data["adjustment_reason"].strip()):
        raise ValidationError("请填写补录或更正依据。")
    lines = list(prior.evidence.order_by("line_no")) if prior else []
    if prior and prior.unit_code != data["unit_code"]:
        if any(line.credited_units is not None for line in lines):
            raise ValidationError("原始明细已有计薪单位，改换单位前须在原依据入口逐项核对。")
        # 切换日、小时或场时，旧单位数字没有换算规则；只接受显式重填的实际及休息数。
        if any(getattr(prior, key) is not None and key not in data for key in ("credited_units", "rest_units")):
            raise ValidationError("单位变化时须按新单位重新填写原有的实际出勤和休息数。")
    # 重新保存原业务日、版本及证明，避免补写总数时丢掉原单采用的实播来源。
    evidence = [AttendanceEvidenceInput(
        business_date=line.business_date,
        source=AttendanceSource(line.source_system_code, line.source_record_key, line.source_version_key,
                                line.source_line_key, line.source_reference, line.source_file_id),
        live_participant_id=line.live_participant_id, started_at=line.started_at, ended_at=line.ended_at,
        duration_seconds=line.duration_seconds, credited_units=line.credited_units,
        conversion_rule_snapshot=line.conversion_rule_snapshot) for line in lines]
    source = AttendanceSource("MANUAL", f"WB-ATT-{job.pk}-{month:%Y%m}",
                              f"FROM-{prior.pk}" if prior else "INITIAL", reference=data["source_reference"])
    return record_attendance_month(employee_id=job.employee_id, employment_id=job.pk, period_month=month, source=source,
        unit_code=data["unit_code"], required_units=data["required_units"],
        credited_units=data.get("credited_units", prior.credited_units if prior else None),
        rest_units=data.get("rest_units", prior.rest_units if prior else None), evidence=evidence,
        supersedes_id=prior.pk if prior else None, adjustment_reason=data.get("adjustment_reason"),
        remark=prior.remark if prior else None, actor_id=actor_id)
