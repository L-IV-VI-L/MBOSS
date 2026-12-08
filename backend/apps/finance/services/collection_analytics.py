"""按到账、退款及核销的独立日期回放资金，按截至日重新求正式应收和各笔未核销款。"""

from datetime import datetime, time

from django.db.models import Q
from django.utils.timezone import localdate

from apps.finance.models import Receivable, ReceivableAllocation
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from kit import money
from .analytics import ZONE, add_amount
from .receivables import _dated, _signed, receivable_payload
from .reconciliation import last_day


def receipt_flows(report, verify_department, *, until, include_opening=False):
    """首页和回款看板共用到账及退款原单。只有计算余额才回放期初凭据。"""
    cash = with_current_settlement_feedback(
        SettlementFeedback.objects.filter(
            project_id__in=report.by_project,
            feedback_kind_code__in=("COLLECTION", "REFUND"),
            occurred_at__lte=datetime.combine(until, time.max, ZONE),
        )
    ).order_by("occurred_at", "pk")
    if not include_opening:
        cash = cash.filter(occurred_at__gte=datetime.combine(report.start, time.min, ZONE))
    events = []
    # 退款与核销冲回可能跨月，并且可能只有一方已办。每笔到账单独回放，不能跨凭据抵消负余额。
    for item in cash.iterator():
        verify_department("finance.receipt", item.confirmed_department_id)
        day = localdate(item.occurred_at, ZONE)
        is_refund = item.feedback_kind_code == "REFUND"
        amount = (
            abs(item.collection_amount)
            if is_refund and item.collection_amount is not None
            else item.collection_amount
        )
        signed = -amount if is_refund and amount is not None else amount
        if include_opening:
            key = item.related_financial_record_key if is_refund else item.financial_record_key
            events.append((day, item.project_id, (key or "").casefold(), signed,
                           not is_refund, item.pk, item.financial_record_key))
        if report.start <= day <= report.end:
            report.flow(
                item.project_id, day, "refunds" if is_refund else "cash", amount
            )
            report.source(
                "refunds" if is_refund else "cash", "退款" if is_refund else "到账",
                item.financial_record_key,
                day,
                signed,
                "finance.receipt",
                item.pk,
            )
    return events


def collection_report(report, verify_department):
    """所有项目批量读同一快照。流量只看所选期间，存量要回放期初和此前的核销。"""
    cutoffs = sorted({report.as_of, *(last_day(month) for month in report.months)})
    until = max(cutoffs)
    events = receipt_flows(report, verify_department, until=until, include_opening=True)

    debts = Receivable.objects.filter(
        project_id__in=report.by_project, status_code="CONFIRMED"
    )
    for dept in (
        debts.filter(
            Q(opening_as_of__lte=until)
            | Q(opening_as_of__isnull=True, recognized_on__lte=until)
        )
        .order_by()
        .values_list("settlement_feedback__confirmed_department_id", flat=True)
        .distinct()
    ):
        verify_department("finance.receivable", dept)
    moves = ReceivableAllocation.objects.filter(
        receivable__in=debts, effective_on__lte=until
    ).select_related("receivable", "receipt", "refund")
    for move in moves.iterator():
        debt = move.receivable
        verify_department("finance.receipt", move.receipt.confirmed_department_id)
        if move.refund_id:
            verify_department("finance.receipt", move.refund.confirmed_department_id)
        signed = _signed(move.kind, move.amount)
        key = move.receipt.financial_record_key or ""
        events.append(
            (
                move.effective_on,
                debt.project_id,
                key.casefold(),
                -signed,
                False,
                None,
                None,
            )
        )
        if report.start <= move.effective_on <= report.end:
            report.flow(debt.project_id, move.effective_on, "applied", signed)
            report.source(
                "applied", "核销" if move.kind == "ALLOCATE" else "冲回",
                debt.receivable_no,
                move.effective_on,
                signed,
                "finance.receivable",
                debt.pk,
            )
    receipt_balances(report, events, cutoffs)
    for day in cutoffs:
        # 正式应收只取确认或期初生效的单据，本金纠错和核销冲回均受截至日限制。
        valid = debts.filter(
            Q(opening_as_of__lte=day)
            | Q(opening_as_of__isnull=True, recognized_on__lte=day)
        )
        for debt in _dated(valid, day).iterator():
            balance = money.d(receivable_payload(debt, day)["balance"])
            report.stock(debt.project_id, day, "balance", balance)
            if day == report.as_of:
                report.source(
                    "balance", "截至日应收余额",
                    debt.receivable_no,
                    day,
                    balance,
                    "finance.receivable",
                    debt.pk,
                )


def receipt_balances(report, events, cutoffs):
    """流入计正，退款及核销计负。来源冲突、孤立退款或超额占用保留待核。"""
    events.sort(key=lambda event: event[0])
    balances = {}
    originals = {}
    ambiguous = set()
    offset = 0
    for cutoff in cutoffs:
        while offset < len(events) and events[offset][0] <= cutoff:
            day, project_id, number, value, is_original, pk, label = events[offset]
            key = (project_id, number)
            if is_original:
                if key in originals:
                    ambiguous.add(key)
                originals[key] = (pk, label)
            balances[key] = add_amount(balances.get(key, money.ZERO), value)
            offset += 1
        for key, value in balances.items():
            project_id, number = key
            source = originals.get(key)
            if (
                not source
                or not number
                or key in ambiguous
                or value is None
                or value < 0
            ):
                value = None
            report.stock(project_id, cutoff, "unapplied", value)
            if (
                report.detail
                and cutoff == report.as_of
                and source
                and value != money.ZERO
            ):
                pk, label = source
                report.source(
                    "unapplied", "截至日未核销", label, cutoff, value, "finance.receipt", pk
                )
