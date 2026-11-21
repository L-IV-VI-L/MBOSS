"""从确认出勤更正核对单段封账工资的差额，保留原工资和入账证据。"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.hr.models import Assignment, AttendanceMonth, Employee, PayrollAdjustment, PayrollBatch, PayrollLine, RecordStatus
from apps.hr.services.attendance import _lock_live_projects, assert_attendance_live_evidence_current, attendance_live_project_ids
from apps.hr.services.payroll import (
    _amount, _batch, _date, _digest, _effective_wages, _gross_fingerprint, _open, _payable_dates,
    _prorated_wage_amount, _seal, _segment_identity, _text, _wage_amounts, payroll_line_amount,
)
from apps.hr.services.payroll_versions import effective_payroll_records
from kit import money


ATTENDANCE_DELTA_SOURCE = "ATTENDANCE_DELTA"
_SOURCE_PREFIX = "PAYROLL-ATTENDANCE:"
_CONFIRMED = RecordStatus.CONFIRMED
_VOID = RecordStatus.VOID
_STALE = "出勤补差的确认来源或累计入账基线已变化，请重新核对。"


@dataclass(frozen=True, slots=True)
class AttendanceCorrectionReview:
    """同一工资行按已确认新出勤折算的原金额、已入账基线和剩余差。"""

    line: PayrollLine
    original: AttendanceMonth
    revised: AttendanceMonth
    original_amount: Decimal
    baseline_amount: Decimal
    revised_amount: Decimal
    prorated_base: Decimal
    fixed_amount: Decimal
    baseline_attendance_id: int
    minimum_period_month: date
    pending: PayrollAdjustment | None
    pending_is_current: bool
    waiting_for_payroll: bool
    manual_corrections: int
    preview_token: str

    @property
    def delta(self):
        return money.sub(self.revised_amount, self.baseline_amount)

    @property
    def can_submit(self):
        return self.delta > 0 and not self.waiting_for_payroll and not self.manual_corrections

    @property
    def can_void_pending(self):
        return self.delta <= 0 and self.pending is not None and not self.waiting_for_payroll and not self.manual_corrections


def _source_key(line_id):
    return f"{_SOURCE_PREFIX}{line_id}"


def _original_lines():
    return PayrollLine.objects.filter(
        line_code="ATTENDANCE", wage_standard_id__isnull=False,
        payroll_record__attendance_month_id__isnull=False, payroll_record__status_code=_CONFIRMED,
        payroll_record__employment__status_code=_CONFIRMED,
        payroll_record_id__in=effective_payroll_records("net"), payroll_record__batch__closed_at__isnull=False,
        payroll_record__batch__status_code=_CONFIRMED,
        payroll_record__batch__batch_kind_code=PayrollBatch.Kind.REGULAR,
    ).select_related("payroll_record__batch", "payroll_record__attendance_month", "payroll_record__employment")


def list_attendance_correction_lines(period_month):
    """列出该工资月已有确认新版出勤的单段有效封账工资行。"""
    if _date(period_month).day != 1:
        raise ValidationError("请选择工资月第一天。")
    another_segment = PayrollLine.objects.filter(payroll_record_id=OuterRef("payroll_record_id"), line_code="ATTENDANCE").exclude(pk=OuterRef("pk"))
    revised = AttendanceMonth.objects.filter(
        employee_id=OuterRef("payroll_record__employee_id"), employment_id=OuterRef("payroll_record__employment_id"),
        period_month=OuterRef("payroll_record__attendance_month__period_month"), status_code=_CONFIRMED,
        revision_no__gt=OuterRef("payroll_record__attendance_month__revision_no"),
    )
    return _original_lines().filter(~Exists(another_segment), Exists(revised), payroll_record__batch__period_month=period_month).order_by(
        "payroll_record__employee_name_snapshot", "payroll_record_id", "pk",
    )


def _find_line(line_id):
    if type(line_id) is not int or not 1 <= line_id < 2**63:
        raise ValidationError("请选择有效的原工资出勤行。")
    line = _original_lines().filter(pk=line_id).first()
    if line is None:
        raise ValidationError("请选择仍有效的已封账常规工资出勤行。")
    return line


def _newest_confirmed_attendance_ids(original_ids):
    originals = AttendanceMonth.objects.filter(pk__in=original_ids)
    heads = []
    for original in originals:
        head = AttendanceMonth.objects.filter(
            employee_id=original.employee_id, employment_id=original.employment_id, period_month=original.period_month,
            status_code=_CONFIRMED,
        ).order_by("-revision_no").values_list("pk", flat=True).first()
        if head:
            heads.append(head)
    return heads


def attendance_adjustment_project_ids(adjustments):
    """取本次补差使用的新出勤的项目锁，原冻结基线仅供读取。"""
    attendance_ids = []
    for adjustment in adjustments.filter(source_system_code=ATTENDANCE_DELTA_SOURCE):
        target = _open(adjustment).get("revised_attendance_id")
        if type(target) is int and target > 0:
            attendance_ids.append(target)
    return attendance_live_project_ids(attendance_ids)


def _confirmed_revised_attendance(payroll, original):
    if (original.status_code != _CONFIRMED or original.employee_id != payroll.employee_id
            or original.employment_id != payroll.employment_id):
        raise ValidationError("原出勤与工资任用不一致，请核对原结果。")
    chain = AttendanceMonth.objects.filter(employee_id=original.employee_id, employment_id=original.employment_id,
                                           period_month=original.period_month, revision_no__gte=original.revision_no)
    revised = chain.filter(status_code=_CONFIRMED).order_by("-revision_no").first()
    if revised.pk == original.pk:
        raise ValidationError("请先确认同一任用及业务月的新版出勤。")
    parents = dict(chain.values_list("pk", "supersedes_id"))
    cursor, seen = revised.pk, set()
    while cursor != original.pk:
        if cursor is None or cursor in seen:
            raise ValidationError("新版出勤与原工资采用的出勤链不一致。")
        seen.add(cursor)
        cursor = parents.get(cursor)
    if (revised.unit_code != original.unit_code or revised.unit_code == AttendanceMonth.Unit.UNRESOLVED
            or revised.required_units is None or revised.required_units <= 0 or revised.credited_units is None):
        raise ValidationError("新版出勤须沿用原计薪单位，且确认应出勤和计薪数量。")
    assert_attendance_live_evidence_current(revised)
    return revised


def _frozen_attendance_amounts(line, original, revised):
    payroll = line.payroll_record
    lines = list(payroll.lines.all())
    if sum(item.line_code == "ATTENDANCE" for item in lines) != 1:
        raise ValidationError("原工资有多个出勤工资段，须单独核定分段调整。")
    if not constant_time_compare(payroll.gross_fingerprint, _gross_fingerprint(payroll, payroll.batch, lines)):
        raise ValidationError("原工资应发指纹无法核对。")
    start, end = _payable_dates(payroll.batch, payroll.employment)
    period = (start.isoformat(), end.isoformat())
    source = line.source_snapshot
    if (source.get("attendance_id"), source.get("from"), source.get("to")) != (original.pk, *period) or original.period_month != start.replace(day=1):
        raise ValidationError("原工资的出勤版本或有效核算区间已有变动，请单独核对。")
    assignment = Assignment.objects.filter(
        employment_id=payroll.employment_id, status_code=_CONFIRMED, valid_from__lte=start,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=end)).order_by("-valid_from", "pk").first()
    segments = _effective_wages(payroll.employment, start, end)
    if (assignment is None or assignment.pk != payroll.assignment_id or len(segments) != 1
            or _segment_identity(segments[0]) != (line.wage_standard_id, *period)):
        raise ValidationError("原任职、工资标准或工资分段已有变动，请单独核对。")
    evidence = _open(line)
    base, fixed = money.d(_amount(evidence.get("standard_amount"))), money.d(_amount(evidence.get("fixed_amount")))
    standard = _wage_amounts(segments[0])
    if ((base, fixed) != (standard["PRORATE"] or money.ZERO, standard["NOT_PRORATE"] or money.ZERO)
            or original.required_units is None or original.required_units <= 0 or original.credited_units is None
            or (money.d(evidence["required_units"]), money.d(evidence["credited_units"])) != (original.required_units, original.credited_units)):
        raise ValidationError("原工资的冻结折算基数或出勤量无法核对。")
    original_amount = money.d(_amount(evidence["amount"]))
    if _prorated_wage_amount(base, fixed, original.required_units, original.credited_units) != original_amount:
        raise ValidationError("原工资的出勤折算金额无法核对。")
    revised_amount = _prorated_wage_amount(base, fixed, revised.required_units, revised.credited_units)
    return original_amount, revised_amount, base, fixed


def _adjustments(line):
    return PayrollAdjustment.objects.filter(original_payroll_record_id=line.payroll_record_id,
        employment_id=line.payroll_record.employment_id, source_system_code=ATTENDANCE_DELTA_SOURCE,
        source_record_key=_source_key(line.pk),
    ).select_related("successor").order_by("pk")


def batch_has_attendance_correction(batch):
    """待审旧版可退出，实际冻结采用继续保护原批次和补差批次。"""
    active = PayrollAdjustment.objects.filter(
        original_payroll_record__batch=batch, source_system_code=ATTENDANCE_DELTA_SOURCE, successor__isnull=True,
    ).exclude(status_code=_VOID)
    if active.exists():
        return True
    return PayrollLine.objects.filter(
        Q(payroll_record__batch=batch) | Q(adjustment__original_payroll_record__batch=batch),
        adjustment__source_system_code=ATTENDANCE_DELTA_SOURCE, payroll_record__gross_confirmed_at__isnull=False,
    ).exclude(Q(payroll_record__status_code=_VOID) | Q(payroll_record__batch__status_code=_VOID)).exists()


def _confirmed_adoptions(adjustments):
    used = PayrollLine.objects.filter(
        adjustment__in=adjustments, payroll_record_id__in=effective_payroll_records("gross"),
    ).select_related("payroll_record__batch")
    adoptions = {}
    for line in used:
        if line.adjustment_id in adoptions:
            raise ValidationError("同一出勤补差已进入多个确认批次，请先核对历史入账。")
        adoptions[line.adjustment_id] = line
    return adoptions


def _ledger(line, original, original_amount):
    payroll = line.payroll_record
    baseline_id, baseline_amount, baseline_revision = original.pk, original_amount, original.revision_no
    earliest_month = payroll.batch.period_month
    waiting, pending = False, None
    adjustments = list(_adjustments(line))
    adoptions = _confirmed_adoptions(adjustments)
    for adjustment in adjustments:
        used = adoptions.get(adjustment.pk)
        superseded = hasattr(adjustment, "successor")
        if used is None:
            if superseded or adjustment.status_code == _VOID:
                continue
            if pending is not None:
                raise ValidationError("存在多份未入账出勤补差，请先对账。")
            pending = adjustment
            continue
        batch = used.payroll_record.batch
        if (superseded or adjustment.status_code != _CONFIRMED
                or batch.batch_kind_code != PayrollBatch.Kind.SUPPLEMENT):
            raise ValidationError("出勤补差采用的批次版本无法核对。")
        if not batch.closed_at:
            waiting = True
            continue
        evidence = _open(adjustment)
        amount = money.d(evidence["amount"])
        if (used.payroll_record.status_code != _CONFIRMED or waiting or pending is not None
                or evidence.get("original_line_id") != line.pk or evidence.get("original_gross_fingerprint") != payroll.gross_fingerprint
                or evidence.get("baseline_attendance_id") != baseline_id or evidence.get("baseline_amount") != money.fmt(baseline_amount)
                or evidence.get("revised_attendance_revision", 0) <= baseline_revision or evidence["amount"] != payroll_line_amount(used)
                or amount <= 0 or money.fmt(money.add(baseline_amount, amount)) != evidence.get("revised_amount")
                or batch.period_month != adjustment.period_month or adjustment.period_month < earliest_month):
            raise ValidationError("出勤补差的累计版本或实际采用金额不一致，请先对账。")
        baseline_id = evidence["revised_attendance_id"]
        baseline_revision = evidence["revised_attendance_revision"]
        baseline_amount = money.add(baseline_amount, amount)
        earliest_month = batch.period_month
    return baseline_id, baseline_amount, baseline_revision, earliest_month, pending, waiting


def _review(line):
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE

    payroll = line.payroll_record
    original = payroll.attendance_month
    revised = _confirmed_revised_attendance(payroll, original)
    try:
        with localcontext() as precision:
            precision.prec = 42
            original_amount, revised_amount, base, fixed = _frozen_attendance_amounts(line, original, revised)
            baseline_id, baseline_amount, baseline_revision, earliest_month, pending, waiting = _ledger(line, original, original_amount)
    except (ArithmeticError, KeyError, TypeError, ValueError):
        raise ValidationError("原工资或已入账的出勤补差证据无法核对。") from None
    if revised.revision_no < baseline_revision or revised.revision_no == baseline_revision and revised_amount != baseline_amount:
        raise ValidationError("当前确认出勤与已入账的出勤版本不一致，请先对账。")
    identity = _digest([line.pk, payroll.gross_fingerprint, payroll.assignment_id, line.wage_standard_id, original.pk,
                        line.source_snapshot["from"], line.source_snapshot["to"], baseline_id, money.fmt(baseline_amount), revised.pk, revised.revision_no,
                        revised.unit_code, str(revised.required_units), str(revised.credited_units), money.fmt(revised_amount), earliest_month.isoformat()])
    token = salted_hmac("mboss.hr.attendance-correction.v1", identity, algorithm="sha256").hexdigest()
    manual = payroll.corrections.filter(original_performance_line__isnull=True, successor__isnull=True).exclude(
        source_system_code__in=(ATTENDANCE_DELTA_SOURCE, ROLE_GROUP_DELTA_SOURCE),
    ).exclude(status_code=_VOID).count()
    return AttendanceCorrectionReview(
        line, original, revised, original_amount, baseline_amount, revised_amount, base, fixed, baseline_id, earliest_month,
        pending, bool(pending and _open(pending).get("preview_token") == token), waiting, manual, token,
    )


def review_attendance_correction(original_line_id):
    """仅依据确认出勤和原有效封账工资读取有符号差额。"""
    return _review(_find_line(original_line_id))


@transaction.atomic
def record_attendance_correction(*, original_line_id, period_month, reason, preview_token, replace_pending_id=None,
                                 void_pending=False, actor_id=None):
    """登记正差待审版本，或明确作废尚未采用的过时正差。"""
    if (_date(period_month).day != 1 or not isinstance(preview_token, str) or not re.fullmatch(r"[a-f0-9]{64}", preview_token)
            or type(void_pending) is not bool or type(original_line_id) is not int or not 1 <= original_line_id < 2**63
            or replace_pending_id is not None and (type(replace_pending_id) is not int or not 1 <= replace_pending_id < 2**63)):
        raise ValidationError("请按最新核对结果选择入账月份和待处理版本。")
    reason = _text(reason, "出勤补差核对说明", 2000)
    origin = {"source_system_code": ATTENDANCE_DELTA_SOURCE, "source_record_key": _source_key(original_line_id), "source_line_key": "ROOT",
              "source_version_key": _digest([preview_token, period_month.isoformat(), replace_pending_id, void_pending])}
    replay = _replayed_adjustment(origin, period_month, reason, replace_pending_id)
    if replay is not None:
        return replay
    line = _find_line(original_line_id)
    _batch(line.payroll_record.batch_id)
    attendance_ids = _newest_confirmed_attendance_ids([line.payroll_record.attendance_month_id])
    _lock_live_projects(attendance_live_project_ids(attendance_ids))
    Employee.objects.select_for_update().get(pk=line.payroll_record.employee_id)
    replay = _replayed_adjustment(origin, period_month, reason, replace_pending_id)
    if replay is not None:
        return replay

    # 员工锁之前如出现更正，只允许本次继续使用已经锁定的新版。
    if _newest_confirmed_attendance_ids([line.payroll_record.attendance_month_id]) != attendance_ids:
        raise ValidationError(_STALE)

    line = _find_line(original_line_id)
    review = _review(line)
    pending = review.pending
    valid_month_and_action = (review.can_void_pending and period_month == pending.period_month if void_pending
                              else review.can_submit and period_month >= review.minimum_period_month)
    if (not valid_month_and_action or not constant_time_compare(preview_token, review.preview_token)
            or (pending.pk if pending else None) != replace_pending_id):
        raise ValidationError(_STALE)
    key = _digest([ATTENDANCE_DELTA_SOURCE, line.pk, review.baseline_attendance_id])
    if pending and pending.adjustment_key != key:
        raise ValidationError(_STALE)
    previous = pending or PayrollAdjustment.objects.filter(adjustment_key=key).order_by("-revision_no").first()
    if pending is None and previous is not None and previous.status_code != _VOID:
        raise ValidationError(_STALE)
    row = PayrollAdjustment(
        **origin, original_payroll_record=line.payroll_record, employment_id=line.payroll_record.employment_id,
        period_month=period_month, adjustment_category_code=PayrollAdjustment.Category.CORRECTION, adjustment_key=key,
        revision_no=previous.revision_no + 1 if previous else 1, supersedes=previous, reason=reason,
        status_code=_VOID if void_pending else RecordStatus.DRAFT,
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    delta_amount = _amount(review.delta, signed=True)
    _seal(row, {
        "amount": "0.00" if void_pending else delta_amount, "reviewed_delta_amount": delta_amount,
        "replace_pending_id": replace_pending_id, "original_line_id": line.pk,
        "original_gross_fingerprint": line.payroll_record.gross_fingerprint, "original_attendance_id": review.original.pk,
        "original_attendance_revision": review.original.revision_no, "baseline_attendance_id": review.baseline_attendance_id,
        "revised_attendance_id": review.revised.pk, "revised_attendance_revision": review.revised.revision_no,
        "wage_standard_id": line.wage_standard_id, "unit_code": review.revised.unit_code,
        "required_units": str(review.revised.required_units), "credited_units": str(review.revised.credited_units),
        "prorated_base": money.fmt(review.prorated_base), "fixed_amount": money.fmt(review.fixed_amount),
        "business_period_start": line.source_snapshot["from"], "business_period_end": line.source_snapshot["to"],
        "original_amount": money.fmt(review.original_amount), "baseline_amount": money.fmt(review.baseline_amount),
        "revised_amount": money.fmt(review.revised_amount), "preview_token": review.preview_token,
    })
    row.save(force_insert=True)
    return row


def _replayed_adjustment(origin, period_month, reason, replace_pending_id):
    replay = PayrollAdjustment.objects.filter(**origin).first()
    if replay is not None and (replay.period_month, replay.reason, _open(replay).get("replace_pending_id")) != (
        period_month, reason, replace_pending_id,
    ):
        raise ValidationError("同一出勤补差请求已有不同内容，请核对原登记。")
    return replay


def validate_attendance_correction(adjustment):
    """在确认及入薪前重验待审正差和实际入账基线。"""
    key = re.fullmatch(rf"{_SOURCE_PREFIX}([1-9][0-9]{{0,18}})", adjustment.source_record_key)
    if key is None:
        raise ValidationError(_STALE)
    review = review_attendance_correction(int(key[1]))
    evidence = _open(adjustment)
    if (not review.can_submit or not review.pending_is_current or review.pending.pk != adjustment.pk
            or review.line.payroll_record_id != adjustment.original_payroll_record_id
            or evidence.get("original_line_id") != review.line.pk or evidence.get("original_gross_fingerprint") != review.line.payroll_record.gross_fingerprint
            or evidence.get("wage_standard_id") != review.line.wage_standard_id or evidence.get("revised_attendance_id") != review.revised.pk
            or adjustment.period_month < review.minimum_period_month or evidence.get("amount") != money.fmt(review.delta)):
        raise ValidationError(_STALE)


def attendance_correction_needs_review(adjustment):
    """标识未入账差额是否需要重新核对。"""
    try:
        validate_attendance_correction(adjustment)
    except ValidationError:
        return True
    return False


def attendance_correction_snapshot(adjustment):
    """从原加密快照回看采用来源和差额，供工资详情展示。"""
    evidence = _open(adjustment)
    fields = ("original_line_id", "original_attendance_id", "original_attendance_revision", "baseline_attendance_id",
              "revised_attendance_id", "revised_attendance_revision", "wage_standard_id", "unit_code", "required_units", "credited_units",
              "prorated_base", "fixed_amount",
              "business_period_start", "business_period_end", "original_amount", "baseline_amount", "revised_amount", "amount")
    return {"adjustment_id": adjustment.pk, **{field: evidence[field] for field in fields}}
