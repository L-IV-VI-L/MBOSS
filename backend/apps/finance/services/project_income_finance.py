"""按业务月取得本页项目的确认结算及其关联应收，回款以月底有效核销为准。"""
from collections import defaultdict
from django.db.models import Count, F, Q, Window
from kit import money
from apps.finance.models import Receivable, ReceivableAllocation
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from .receivables import _dated, receivable_payload
from .reconciliation import last_day


def finance_sources(project_ids, month, *, detail):
    """按页批取，确认收入与实际结款共用原单但分别取金额；应收始终按原单关联的业务月。"""
    end = last_day(month)
    settlements = defaultdict(list)
    current = with_current_settlement_feedback(SettlementFeedback.objects.all()).filter(
        project_id__in=project_ids, business_period_month=month, feedback_kind_code="SETTLEMENT",
    )
    # 用原字段的数据库排序规则判重，与财务对账的 GROUP BY financial_record_key 保持一致。
    numbered = current.annotate(number_count=Window(Count("pk"), partition_by=["project_id", "financial_record_key"]))
    for row in numbered.order_by("project_id", "financial_record_key", "pk"):
        settlements[row.project_id].append(row)
    debts = Receivable.objects.filter(
        project_id__in=project_ids, status_code="CONFIRMED", settlement_feedback__business_period_month=month,
        settlement_feedback__feedback_kind_code="SETTLEMENT", settlement_feedback__status_code="CONFIRMED",
        settlement_feedback__project_id=F("project_id"),
    ).filter(Q(opening_as_of__lte=end) | Q(opening_as_of=None, recognized_on__lte=end))
    receivables = defaultdict(list)
    for row in _dated(debts, end).order_by("pk"):
        receivables[row.project_id].append(row)
    movements = defaultdict(list)
    if detail:
        booked = ReceivableAllocation.objects.filter(receivable__in=debts, effective_on__lte=end)
        for row in booked.select_related("receipt").order_by("effective_on", "pk"):
            movements[row.receivable_id].append(row)
    return settlements, receivables, movements


def settlement_values(rows):
    """重复业务原单和缺金额须待核，每组金额都须全部有据才能加总。"""
    conflict = any(row.number_count > 1 for row in rows)
    def total(attr):
        amounts = [getattr(row, attr) for row in rows]
        if amounts and not conflict and None not in amounts:
            return money.fmt(money.sum_money(amounts))
        return None
    income = total("recognized_income_amount")
    status = "待确认" if not rows else "待核对" if income is None else "已确认"
    return {"recognized_income": income, "actual_settlement": total("settlement_amount"), "income_status": status}


def receivable_values(rows, month):
    """仅关联本业务月的确认应收，区分尚无原单、零核销及已经结清。"""
    if not rows:
        return {"received_amount": None, "remaining_amount": None, "payment_status": "无已确认关联应收"}
    balance = money.sum_money(receivable_payload(row, last_day(month))["balance"] for row in rows)
    paid = money.sum_money(money.sub(row.allocated_on, row.reversed_on) for row in rows)
    status = "已结清" if balance == 0 else "部分核销" if paid > 0 else "未核销"
    return {"received_amount": money.fmt(paid), "remaining_amount": money.fmt(balance), "payment_status": status}
