"""按原工资实际采用的绩效版本生成可复核的补差。"""

from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.hr.models import Employee, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment, PayrollLine
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.payroll import (
    _amount, _batch, _date, _digest, _lock_payroll_source_projects, _open, _record, _seal, _text, payroll_line_amount,
)
from apps.hr.services.payroll_role_groups import assert_single_item_correction_allowed
from apps.hr.services.performance_inputs import assert_performance_input_sources_current, performance_sources_need_review
from apps.hr.services.performance_results import get_performance_item_amounts
from kit import money


PERFORMANCE_DELTA_SOURCE = "PERFORMANCE_DELTA"
CONFIRMED = RecordStatus.CONFIRMED


@dataclass(frozen=True)
class CorrectionReview:
    """当前正式绩效与已经实际计入工资的金额之间的差额。"""

    line: PayrollLine
    revised: PerformanceItem
    baseline_item_id: int
    original_amount: Decimal
    baseline_amount: Decimal
    revised_amount: Decimal
    waiting_for_payroll: bool
    pending: PayrollAdjustment | None
    manual_corrections: int

    @property
    def delta(self):
        return money.sub(self.revised_amount, self.baseline_amount)


def _original_lines():
    return PayrollLine.objects.filter(
        line_code="PERFORMANCE",
        performance_item__category_code=PerformanceItem.Category.PROJECT_ROLE,
        performance_item__status_code=CONFIRMED,
        payroll_record__status_code=CONFIRMED,
        payroll_record__gross_confirmed_at__isnull=False,
        payroll_record__batch__successor__isnull=True,
    ).exclude(payroll_record__batch__status_code=RecordStatus.VOID).select_related(
        "payroll_record__batch", "performance_item__performance_input",
    )


def list_performance_correction_lines(original_month):
    """列出原工资月已经采用且存在新版确认项目绩效的明细。"""
    if _date(original_month).day != 1:
        raise ValidationError("请选择原工资月份。")
    confirmed = PerformanceItem.objects.filter(status_code=CONFIRMED)
    latest = ~Exists(confirmed.filter(item_key=OuterRef("item_key"), revision_no__gt=OuterRef("revision_no")))
    newer = confirmed.filter(latest, ~performance_sources_need_review("performance_input_id"),
        item_key=OuterRef("performance_item__item_key"), revision_no__gt=OuterRef("performance_item__revision_no"))
    single_item_allowed = Q(source_snapshot__role_group__isnull=True) | ~Q(source_snapshot__role_group__mode="MUTEX")
    return _original_lines().filter(
        single_item_allowed, Exists(newer), payroll_record__batch__period_month=original_month,
    ).order_by(
        "payroll_record__employee_name_snapshot", "payroll_record_id", "line_no",
    )


def _current_result(line):
    assert_single_item_correction_allowed(line)
    old = line.performance_item
    revised = PerformanceItem.objects.filter(
        item_key=old.item_key, status_code=CONFIRMED, revision_no__gt=old.revision_no,
        employee_id=line.payroll_record.employee_id, employment_id=line.payroll_record.employment_id,
        period_month=old.period_month, category_code=old.category_code,
    ).select_related("performance_input").order_by("-revision_no").first()
    if revised is None:
        raise ValidationError("原工资实际采用的项目绩效尚无新版确认结果。")
    return revised


def review_performance_correction(original_line_id):
    """重算建议差额，只扣除已进入当前封账工资批次的结构化补差。"""
    from apps.hr.services.payroll_attendance_corrections import ATTENDANCE_DELTA_SOURCE
    from apps.hr.services.payroll_role_group_corrections import ROLE_GROUP_DELTA_SOURCE

    line = _record(_original_lines(), pk=original_line_id)
    revised = _current_result(line)
    # 历史工资采用的基线保持原样，只检查本次要新采用的绩效来源。
    assert_performance_input_sources_current(revised.performance_input_id)
    revised_amount = get_performance_item_amounts(revised).net_amount
    if revised_amount is None:
        raise ValidationError("最新确认的绩效金额不完整，请核对来源。")
    original_amount = money.d(payroll_line_amount(line))
    adjustments = line.performance_corrections.exclude(status_code=RecordStatus.VOID).filter(
        successor__isnull=True,
    ).select_related("revised_performance_item").order_by("revised_performance_item__revision_no")
    frozen = PayrollLine.objects.filter(
        adjustment__in=adjustments, payroll_record__batch__successor__isnull=True,
        payroll_record__gross_confirmed_at__isnull=False,
    ).exclude(payroll_record__status_code=RecordStatus.VOID).exclude(payroll_record__batch__status_code=RecordStatus.VOID)
    adopted = {}
    for used in frozen.select_related("payroll_record__batch"):
        if used.adjustment_id in adopted:
            raise ValidationError("同一补差在多个有效批次中已确认，请先对账。")
        adopted[used.adjustment_id] = used

    baseline_item_id, baseline_amount = line.performance_item_id, original_amount
    waiting_for_payroll, pending = False, None
    for adjustment in adjustments:
        used = adopted.get(adjustment.pk)
        if used is None:
            if pending is not None:
                raise ValidationError("原工资明细有多份待处理补差，请先核对。")
            pending = adjustment
        elif used.payroll_record.batch.closed_at is None:
            waiting_for_payroll = True
        else:
            evidence = _open(adjustment)
            if evidence["baseline_item_id"] != baseline_item_id or evidence["amount"] != payroll_line_amount(used):
                raise ValidationError("历史补差版本或实际采用金额不一致，请先对账。")
            baseline_item_id = adjustment.revised_performance_item_id
            baseline_amount = money.add(baseline_amount, evidence["amount"])

    manual_corrections = line.payroll_record.corrections.filter(
        original_performance_line__isnull=True,
    ).exclude(source_system_code__in=(ROLE_GROUP_DELTA_SOURCE, ATTENDANCE_DELTA_SOURCE)).exclude(status_code=RecordStatus.VOID).count()
    return CorrectionReview(line, revised, baseline_item_id, original_amount, baseline_amount, revised_amount,
                            waiting_for_payroll, pending, manual_corrections)


@transaction.atomic
def record_performance_correction(*, original_line_id, revised_item_id, period_month, reason,
                                  replace_pending_id=None, actor_id=None):
    """保存当前确认绩效与已计入原工资金额的待审差额，原记录保持可复核。"""
    pointer = _record(PayrollLine.objects.select_related("payroll_record"), pk=original_line_id)
    _batch(pointer.payroll_record.batch_id)
    _lock_payroll_source_projects([revised_item_id])
    Employee.objects.select_for_update().get(pk=pointer.payroll_record.employee_id)
    if _date(period_month).day != 1 or period_month < pointer.payroll_record.batch.period_month:
        raise ValidationError("补差入账月不能早于原工资月。")
    reason = _text(reason, "补差核对说明", 2000)
    replay = PayrollAdjustment.objects.filter(original_performance_line_id=original_line_id,
                                               revised_performance_item_id=revised_item_id).first()
    if replay is not None:
        if (replay.period_month, replay.reason, replay.supersedes_id) != (period_month, reason, replace_pending_id):
            raise ValidationError("该确认绩效版本已有对应补差，请按原补差记录核对。")
        return replay

    review = review_performance_correction(original_line_id)
    if review.revised.pk != revised_item_id:
        raise ValidationError("绩效已有新版确认结果，请重新查看差额。")
    if review.waiting_for_payroll:
        raise ValidationError("前一补差已进入应发，请先完成该批次实发及封账。")
    pending = review.pending
    if (pending.pk if pending else None) != replace_pending_id:
        raise ValidationError("有待处理补差时，须明确选择由本版替代。")
    if review.delta == 0:
        raise ValidationError("本次无应补差额。")

    line, revised = review.line, review.revised
    key = _digest([PERFORMANCE_DELTA_SOURCE, line.pk, review.baseline_item_id])
    if pending and pending.adjustment_key != key:
        raise ValidationError("待处理补差的已采用基线已经变化，请先对账。")
    row = PayrollAdjustment(
        original_performance_line=line, revised_performance_item=revised, original_payroll_record=line.payroll_record,
        employment_id=line.payroll_record.employment_id, period_month=period_month,
        adjustment_category_code=PayrollAdjustment.Category.CORRECTION, adjustment_key=key,
        revision_no=pending.revision_no + 1 if pending else 1, supersedes=pending,
        source_system_code=PERFORMANCE_DELTA_SOURCE, source_record_key=f"PAYROLL-LINE:{line.pk}",
        source_version_key=str(revised.pk), source_line_key="ROOT", reason=reason,
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    _seal(row, {
        "amount": _amount(review.delta, signed=True), "original_amount": _amount(review.original_amount, signed=True),
        "baseline_amount": _amount(review.baseline_amount, signed=True), "revised_amount": _amount(review.revised_amount, signed=True),
        "original_item_id": line.performance_item_id, "baseline_item_id": review.baseline_item_id, "revised_item_id": revised.pk,
        "original_input_id": line.performance_item.performance_input_id, "revised_input_id": revised.performance_input_id,
        "business_period_start": revised.performance_input.business_period_start.isoformat(),
        "business_period_end": revised.performance_input.business_period_end.isoformat(),
    })
    row.save(force_insert=True)
    return row


def validate_performance_correction(adjustment):
    """在调整确认和工资采用前复核同一任用的待审版本与实际入账基线。"""
    review = review_performance_correction(adjustment.original_performance_line_id)
    evidence = _open(adjustment)
    if (review.waiting_for_payroll or review.pending is None or review.pending.pk != adjustment.pk
        or review.revised.pk != adjustment.revised_performance_item_id or review.baseline_item_id != evidence["baseline_item_id"]
        or review.delta != money.d(evidence["amount"])):
        raise ValidationError("绩效补差的来源或入账基线已有变化，请重新核对。")
