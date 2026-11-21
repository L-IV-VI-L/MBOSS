"""核对指定批次及任用的当前计薪来源，分阶段说明待补及待选择事项。"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from apps.hr.models import AttendanceMonth, Employment, RecordStatus, SocialInput, WageStandard
from apps.hr.payroll_models import PayrollAdjustment, PayrollBatch, PayrollRecord, TaxInput
from apps.hr.services.attendance import AttendanceLiveEvidenceError
from apps.hr.services.payroll import (
    WageCalculationError, _amount, _assert_full_payroll_period_available, _attendance_for, _effective_wages, _open, _payable_dates, _payroll_net_amount,
    _payroll_start_assignment, _record, _selected_payroll_lines, _social_allocation_context, _supplement_assignment,
    _validate_payroll_gross_sources, _wage_amounts,
)
from apps.hr.services.payroll_inputs import get_confirmed_social_input, get_social_input_amounts
from apps.hr.services.payroll_role_groups import RoleGroupError, normalize_role_groups
from kit import money


_CONFIRMED = RecordStatus.CONFIRMED
_OPTION_LIMIT = 30


def _issue(code, message):
    return {"code": code, "message": message}


def _error_issue(default_code, error):
    code = error.code if isinstance(error, (AttendanceLiveEvidenceError, WageCalculationError, RoleGroupError)) else default_code
    return _issue(code, " ".join(error.messages))


def _stage(stage_code, status_code, *, issues=(), sources=()):
    return {"stage_code": stage_code, "status_code": status_code, "issues": list(issues), "sources": list(sources)}


def _source(source_code, record, version, **period):
    return {"source_code": source_code, "id": record.pk, "version": version, **period}


def _corrections(batch):
    return PayrollAdjustment.objects.filter(
        period_month=batch.period_month, adjustment_category_code=PayrollAdjustment.Category.CORRECTION, status_code=_CONFIRMED,
    )


def list_payroll_readiness_options(*, batch_id, query=""):
    """查指定批次涉及的确认任用，按姓名或全历史工号查找。"""
    batch = _record(PayrollBatch.objects.all(), pk=batch_id)
    in_period = Q(hired_on__lt=batch.business_period_end) & (
        Q(left_on__isnull=True) | Q(left_on__gte=batch.business_period_start)
    )
    rows = Employment.objects.filter(status_code=_CONFIRMED).annotate(
        batch_record=Exists(PayrollRecord.objects.filter(batch=batch, employment_id=OuterRef("pk"))),
    )
    relevant = in_period | Q(batch_record=True)
    if batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT:
        rows = rows.annotate(month_correction=Exists(_corrections(batch).filter(employment_id=OuterRef("pk"))))
        relevant |= Q(month_correction=True)
    rows = rows.filter(relevant)
    if query:
        rows = rows.filter(Q(employee__full_name__icontains=query) | Q(employee_no__icontains=query))
    values = list(rows.order_by("employee__full_name", "employee_no", "id").values(
        "id", "employee__full_name", "employee_no",
    )[:_OPTION_LIMIT + 1])
    return {
        "items": [{"id": row["id"], "label": f'{row["employee__full_name"]} · {row["employee_no"]}'} for row in values[:_OPTION_LIMIT]],
        "has_more": len(values) > _OPTION_LIMIT,
    }


def _supplement_trial(batch, job):
    # 补差须经办人明确选择，本处仅确认有一条实际可采用的已确认差额。
    has_negative = False
    for adjustment in _corrections(batch).filter(employment=job).order_by("-revision_no", "id").iterator():
        try:
            lines, _ = _selected_payroll_lines(job, batch, (), (adjustment.pk,), "", lock_special_source=False)
            _supplement_assignment(batch, job, lines, None, (), ())
        except ValidationError:
            continue
        if lines[0][1] < 0:
            has_negative = True
            continue
        return _stage("TRIAL", "ACTION_REQUIRED", issues=(
            _issue("SUPPLEMENT_SELECTION", "请在补差试算中选择确认的历史差额并核对归属。"),
        ))
    if has_negative:
        return _stage("TRIAL", "BLOCKED", issues=(
            _issue("SUPPLEMENT_NEGATIVE_ONLY", "可采用的已确认差额均为负数，须按批准的补差规则复核。"),
        ))
    return _stage("TRIAL", "BLOCKED", issues=(
        _issue("SUPPLEMENT_MISSING", "当前没有可采用的已确认历史差额，请先核对该任用的补差记录。"),
    ))


def _attendance_readiness(batch, job, month):
    candidates = AttendanceMonth.objects.filter(employment=job, period_month=month)
    attendance = candidates.filter(status_code=_CONFIRMED).order_by("-revision_no", "-pk").first()
    if attendance is None:
        if candidates.filter(status_code__in=(RecordStatus.DRAFT, RecordStatus.INCOMPLETE)).exists():
            return None, _issue("ATTENDANCE_UNCONFIRMED", "该任用已有月度出勤草稿，请在月度出勤补齐并确认。")
        return None, _issue("ATTENDANCE_MISSING", "该任用缺少月度出勤，请在月度出勤登记并确认。")
    try:
        _attendance_for(batch, job, attendance.pk)
    except ValidationError as error:
        return None, _error_issue("ATTENDANCE_REVIEW", error)
    if attendance.required_units == 0:
        return attendance, _error_issue("ATTENDANCE_REVIEW", WageCalculationError("wage_segment_zero_required"))
    return attendance, None


def _wage_readiness(job, start, end):
    try:
        segments = _effective_wages(job, start, end)
    except ValidationError:
        has_draft = WageStandard.objects.filter(
            employee_id=job.employee_id, status_code=RecordStatus.DRAFT, valid_from__lt=end,
        ).filter(Q(employment=job) | Q(employment__isnull=True)).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=start),
        ).exists()
        return (), _issue(
            "WAGE_COVERAGE_PENDING" if has_draft else "WAGE_COVERAGE_MISSING",
            "确认的工资标准未完整覆盖业务期间。请复核并确认现有草稿。" if has_draft
            else "确认的工资标准未完整覆盖业务期间。请在工资与社保输入检查适用期及版本。",
        )
    for segment in segments:
        try:
            _wage_amounts(segment)
        except ValidationError as error:
            return segments, _error_issue("WAGE_REVIEW", error)
    return segments, None


def _trial(batch, job, row, editable):
    if row is not None and row.amount_ciphertext:
        return _stage("TRIAL", "DONE")
    if not editable:
        return _stage("TRIAL", "BLOCKED", issues=(_batch_issue(),))
    if batch.batch_kind_code == PayrollBatch.Kind.SUPPLEMENT:
        return _supplement_trial(batch, job)
    try:
        start, end = _payable_dates(batch, job)
    except ValidationError as error:
        return _stage("TRIAL", "BLOCKED", issues=(_error_issue("EMPLOYMENT_PERIOD", error),))
    issues = []
    sources = []
    try:
        _payroll_start_assignment(job, start)
    except ValidationError as error:
        issues.append(_error_issue("ASSIGNMENT_MISSING", error))
    attendance, attendance_issue = _attendance_readiness(batch, job, start.replace(day=1))
    if attendance is not None:
        sources.append(_source("ATTENDANCE", attendance, attendance.revision_no))
    if attendance_issue is not None:
        issues.append(attendance_issue)
    else:
        try:
            _assert_full_payroll_period_available(batch, job, start, end)
        except ValidationError as error:
            issues.append(_error_issue("PAYROLL_PERIOD_CONSUMED", error))
    segments, wage_issue = _wage_readiness(job, start, end)
    sources.extend(_source(
        "WAGE_STANDARD", segment.standard, segment.standard.version_no,
        valid_from=segment.valid_from, valid_to=segment.valid_to,
    ) for segment in segments)
    if wage_issue is not None:
        issues.append(wage_issue)
    if issues:
        return _stage("TRIAL", "BLOCKED", issues=issues, sources=sources)
    if len(segments) > 1:
        return _stage("TRIAL", "ACTION_REQUIRED", issues=(
            _error_issue("WAGE_SEGMENTS", WageCalculationError("wage_segment_review_required")),
        ), sources=sources)
    return _stage("TRIAL", "READY", sources=sources)


def _batch_issue():
    return _issue("BATCH_NOT_EDITABLE", "请选择可编辑的当前批次版本。此版本仅可核对历史状态。")


def _gross(batch, row, editable):
    if row is not None and row.gross_confirmed_at:
        return _stage("GROSS", "DONE")
    if not editable:
        return _stage("GROSS", "BLOCKED", issues=(_batch_issue(),))
    if row is None or row.status_code != RecordStatus.DRAFT or not row.amount_ciphertext:
        return _stage("GROSS", "BLOCKED", issues=(_issue("TRIAL_REQUIRED", "请先完成本任用的应发试算。"),))
    try:
        payload = _open(row)
        if not isinstance(payload.get("request"), list) or len(payload["request"]) != 5 or "performance_merge_basis" not in payload:
            raise ValidationError("本版试算依据无法核对，请重新读取工资草稿。")
        groups = normalize_role_groups(payload.get("performance_role_group_requests", []))
        _validate_payroll_gross_sources(batch, row, payload, groups, lock_special_source=False)
    except ValidationError as error:
        return _stage("GROSS", "BLOCKED", issues=(_error_issue("TRIAL_SOURCES_CHANGED", error),))
    return _stage("GROSS", "READY")


def _net_sources(batch, job, row):
    issues = []
    sources = []
    social = get_confirmed_social_input(employee_id=job.employee_id, period_month=batch.period_month)
    reported = None
    if social is None:
        drafts = SocialInput.objects.filter(
            employee_id=job.employee_id, period_month=batch.period_month,
            status_code__in=(RecordStatus.DRAFT, RecordStatus.INCOMPLETE),
        )
        issues.append(_issue(
            "SOCIAL_UNCONFIRMED" if drafts.exists() else "SOCIAL_MISSING",
            "请在工资与社保输入确认该员工本月社保账单及个人金额。",
        ))
    else:
        sources.append(_source("SOCIAL", social, social.revision_no))
        try:
            reported = get_social_input_amounts(social).personal_amount
        except ValidationError as error:
            issues.append(_error_issue("SOCIAL_REVIEW", error))
        else:
            if reported is None:
                issues.append(_issue("SOCIAL_PERSONAL_MISSING", "本月确认账单未给出个人社保金额。确认为零时请登记 0。"))

    tax = None
    if row is None or not row.gross_confirmed_at:
        issues.insert(0, _issue("GROSS_REQUIRED", "确认应发后，按本版应发指纹接收财务税额。"))
    else:
        latest = TaxInput.objects.filter(payroll_record=row, status_code=_CONFIRMED).order_by("-revision_no", "-pk").first()
        if latest is None:
            issues.insert(0, _issue("TAX_MISSING", "尚未收到本版应发的确认税额。请核对财务反馈，确认零税额须明确登记。"))
        elif not row.gross_fingerprint or latest.gross_fingerprint != row.gross_fingerprint:
            issues.insert(0, _issue("TAX_FINGERPRINT_MISMATCH", "当前税额反馈与本版应发指纹不一致，请复核财务来源。"))
        else:
            sources.append(_source("TAX", latest, latest.revision_no))
            try:
                tax = money.d(_amount(_open(latest).get("tax_amount")))
            except ValidationError as error:
                issues.append(_error_issue("TAX_REVIEW", error))
    return social, reported, tax, issues, sources


def _net(batch, job, row, editable):
    if row is not None and row.status_code == _CONFIRMED and row.gross_confirmed_at:
        return _stage("NET", "DONE")
    if not editable:
        return _stage("NET", "BLOCKED", issues=(_batch_issue(),))
    social, reported, tax, issues, sources = _net_sources(batch, job, row)
    if issues:
        return _stage("NET", "BLOCKED", issues=issues, sources=sources)
    try:
        _, requires_allocation, used = _social_allocation_context(row, social)
        if used > reported:
            return _stage("NET", "BLOCKED", issues=(
                _issue("SOCIAL_ALLOCATION_EXCEEDS", "已采用的社保分额超过本月确认个人金额，请先复核。"),
            ), sources=sources)
        _payroll_net_amount(row, money.ZERO if requires_allocation else reported, tax)
    except ValidationError as error:
        return _stage("NET", "BLOCKED", issues=(_error_issue("NET_REVIEW", error),), sources=sources)
    if requires_allocation:
        return _stage("NET", "ACTION_REQUIRED", issues=(
            _issue("SOCIAL_ALLOCATION_REQUIRED", "请在实发确认中填写经核定的个人社保分额和依据。"),
        ), sources=sources)
    return _stage("NET", "READY", sources=sources)


def get_payroll_readiness(*, batch_id, employment_id):
    """核对当前可用来源和已选工资草稿，不写入或确认结果。"""
    batch = _record(PayrollBatch.objects.all(), pk=batch_id)
    job = _record(Employment.objects.select_related("employee"), pk=employment_id, status_code=_CONFIRMED)
    row = batch.records.filter(employment=job).first()
    editable = batch.status_code == RecordStatus.DRAFT and not hasattr(batch, "successor")
    if batch.status_code == RecordStatus.VOID or row is not None and row.status_code == RecordStatus.VOID:
        stages = [_stage(stage, "BLOCKED", issues=(_issue("VOID_RECORD", "该工资记录或批次已作废。"),))
                  for stage in ("TRIAL", "GROSS", "NET")]
    else:
        stages = [_trial(batch, job, row, editable), _gross(batch, row, editable), _net(batch, job, row, editable)]
    return {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "batch_kind_code": batch.batch_kind_code, "period_month": batch.period_month,
        "business_period_start": batch.business_period_start, "business_period_end": batch.business_period_end,
        "employment_id": job.pk, "employee_no": job.employee_no, "payroll_id": row.pk if row is not None else None,
        "editable": editable, "stages": stages,
    }
