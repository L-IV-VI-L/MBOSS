"""按业务月取得确认结算及其关联应收，按回款截至日回放核销和冲回。"""
from collections import defaultdict
from django.db.models import Count, DateField, F, Q, Sum, Value, Window
from django.db.models.functions import Cast, Greatest
from kit import money
from apps.finance.models import Receivable, ReceivableAllocation, ReceivableCorrection
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import operating_settlements, with_current_settlement_feedback
from .receivables import _dated, _posting_balances, _start, receivable_payload


def currently_allocatable(debts, today):
    """批量确认哪些应收今天还能追加核销，保留已登记的未来核销及本金更正在各日期的占用。"""
    principals = {row.pk: row.amount for row in debts if _start(row) <= today}
    if not principals:
        return set()
    # 历史流水只需截至今天的合计，未来流水仍按日保留。与实际核销共用最低可用额度的算法。
    day = Cast(Greatest("effective_on", Value(today)), output_field=DateField())
    moves = defaultdict(list)
    totals = (ReceivableAllocation.objects.filter(receivable_id__in=principals).order_by()
              .annotate(day=day).values("receivable_id", "day", "kind").annotate(total=Sum("amount")))
    for row in totals:
        moves[row["receivable_id"]].append((row["day"], row["kind"], row["total"]))
    deductions = defaultdict(list)
    corrections = (ReceivableCorrection.objects.filter(receivable_id__in=principals).order_by()
                   .annotate(day=day).values("receivable_id", "day").annotate(total=Sum("delta")))
    for row in corrections:
        deductions[row["receivable_id"]].append((row["day"], -row["total"]))
    eligible = set()
    for key, principal in principals.items():
        _, limit = _posting_balances(principal, moves[key], today, deductions[key])
        if limit > money.ZERO:
            eligible.add(key)
    return eligible


def settlement_sources(project_ids, month, *, invoice_basis=False):
    """按实际结款月或原业务月读取当前结算，保持相同的原单判重规则。"""
    settlements = defaultdict(list)
    sources = SettlementFeedback.objects.filter(project_id__in=project_ids)
    if invoice_basis:
        current = with_current_settlement_feedback(sources).filter(business_period_month=month, feedback_kind_code="SETTLEMENT")
    else:
        current = operating_settlements(sources, month)
    # 用原字段的数据库排序规则判重，与财务对账的 GROUP BY financial_record_key 保持一致。
    numbered = current.annotate(number_count=Window(Count("pk"), partition_by=["project_id", "financial_record_key"]))
    for row in numbered.order_by("project_id", "financial_record_key", "pk"):
        settlements[row.project_id].append(row)
    return settlements


def finance_sources(project_ids, month, as_of, *, detail, invoice_basis=False):
    """经营收入按实际结款月；开票参考和应收继续按原单关联的业务月查回。"""
    settlements = settlement_sources(project_ids, month, invoice_basis=invoice_basis)
    debts = Receivable.objects.filter(
        project_id__in=project_ids, status_code="CONFIRMED", settlement_feedback__business_period_month=month,
        settlement_feedback__feedback_kind_code="SETTLEMENT", settlement_feedback__status_code="CONFIRMED",
        settlement_feedback__project_id=F("project_id"),
    ).filter(Q(opening_as_of__lte=as_of) | Q(opening_as_of=None, recognized_on__lte=as_of))
    receivables = defaultdict(list)
    for row in _dated(debts, as_of).select_related("settlement_feedback").order_by("pk"):
        receivables[row.project_id].append(row)
    movements = defaultdict(list)
    if detail:
        booked = ReceivableAllocation.objects.filter(receivable__in=debts, effective_on__lte=as_of)
        for row in booked.select_related("receipt").order_by("effective_on", "pk"):
            movements[row.receivable_id].append(row)
    return settlements, receivables, movements


def settlement_values(rows, *, invoice_basis=False):
    """重复业务原单和缺金额须待核，每组金额都须全部有据才能加总。"""
    conflict = any(row.number_count > 1 for row in rows)
    def total(attr):
        amounts = [getattr(row, attr) for row in rows]
        if amounts and not conflict and None not in amounts:
            return money.fmt(money.sum_money(amounts))
        return None
    actual = total("settlement_amount")
    income = total("recognized_income_amount") if invoice_basis else actual
    status = "待确认" if not rows else "待核对" if income is None else "已确认"
    return {"recognized_income": income, "actual_settlement": actual, "income_status": status}


def receivable_values(rows, as_of):
    """仅关联本业务月的确认应收，区分尚无原单、零核销及已经结清。"""
    if not rows:
        return {"received_amount": None, "remaining_amount": None, "payment_status": "无已确认关联应收"}
    balance = money.sum_money(receivable_payload(row, as_of)["balance"] for row in rows)
    paid = money.sum_money(money.sub(row.allocated_on, row.reversed_on) for row in rows)
    status = "已结清" if balance == 0 else "部分核销" if paid > 0 else "未核销"
    return {"received_amount": money.fmt(paid), "remaining_amount": money.fmt(balance), "payment_status": status}
