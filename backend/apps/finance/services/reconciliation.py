"""按确认结算的业务月、实际票日、到账时刻及核销生效日分别归集。"""
from calendar import monthrange
from datetime import datetime, time
from zoneinfo import ZoneInfo
from django.db.models import Case, Count, Exists, F, OuterRef, Q, Sum, When
from kit import money
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from .receivables import _dated, receivable_payload


def income_total(rows, month):
    """原单号冲突或已确认结算缺少收入额时保留待核，避免把缺项默认为零。"""
    selected = with_current_settlement_feedback(rows).filter(feedback_kind_code="SETTLEMENT", business_period_month=month)
    grouped = selected.order_by().values("financial_record_key").annotate(count=Count("id"))
    if grouped.filter(count__gt=1).exists() or selected.filter(recognized_income_amount=None).exists():
        return None
    return money.fmt(selected.aggregate(value=Sum("recognized_income_amount", default=money.ZERO))["value"])


def invoice_total(rows, start, end):
    """原票和重开各计一次；实际红票金额取负数。后续草稿保留原确认版。"""
    newer = rows.model.objects.filter(invoice_key=OuterRef("invoice_key"), revision_no__gt=OuterRef("revision_no"), status_code="CONFIRMED")
    valid = rows.filter(~Exists(newer), status_code="CONFIRMED", issued_on__range=(start, end))
    signed = Case(When(exception_kind="CREDIT", then=-F("gross_amount")), default=F("gross_amount"))
    invoices = valid.aggregate(value=Sum(signed, default=money.ZERO))["value"]
    # 直接换开保留原票正额。凭据支持的取消反馈在实际冲减日单列负额，
    # 即使换开在下一月也不提前抵消当月新票。
    cancellations = SettlementFeedback.objects.filter(
        pk__in=rows.filter(status_code="CONFIRMED", cancellation_feedback_id__isnull=False).values("cancellation_feedback_id"),
        feedback_kind_code="INVOICE", status_code="CONFIRMED", business_period_month=start,
    )
    cancelled = cancellations.aggregate(value=Sum("invoice_amount", default=money.ZERO))["value"]
    return money.fmt(money.add(invoices, cancelled))


def receipts_total(rows, start, end):
    """按北京时间的到账时刻归集已确认回款，退款凭据单独留存。"""
    tz = ZoneInfo("Asia/Shanghai")
    dates = (datetime.combine(start, time.min, tzinfo=tz), datetime.combine(end, time.max, tzinfo=tz))
    valid = with_current_settlement_feedback(rows).filter(feedback_kind_code=SettlementFeedback.Kind.COLLECTION, occurred_at__range=dates)
    return money.fmt(valid.aggregate(value=Sum("collection_amount", default=money.ZERO))["value"])


def receivable_totals(rows, start, end, *, applied, balance):
    """本月净核销与月末未清额分别取期间发生额和截至日存量。"""
    values = {}
    eligible = rows.filter(status_code="CONFIRMED").filter(Q(opening_as_of__lte=end) | Q(opening_as_of=None, recognized_on__lte=end))
    if applied:
        from apps.finance.models import ReceivableAllocation
        movements = ReceivableAllocation.objects.filter(receivable_id__in=eligible.values("pk"), effective_on__range=(start, end))
        signed = Case(When(kind="REVERSE", then=-F("amount")), default=F("amount"))
        values["month_applied"] = money.fmt(movements.aggregate(value=Sum(signed, default=money.ZERO))["value"])
    if balance:
        amounts = (receivable_payload(row, end)["balance"] for row in _dated(eligible, end).iterator())
        values["closing_balance"] = money.fmt(money.sum_money(amounts))
    return values


def last_day(month):
    return month.replace(day=monthrange(month.year, month.month)[1])
