"""按实际日期回放同一结算的收款、发票和正式应收，各结算分别求已收待开。"""

from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo
from django.db.models import Exists, OuterRef, Q
from django.utils.timezone import localdate
from kit import money
from apps.pm.models import SettlementFeedback
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from apps.rbac.services.declarations import Ownership
from ..invoice_models import Invoice
from ..models import Receivable, ReceivableAllocation
from .receivables import _dated, receivable_payload


def cash_invoice_report(project, month, end, authorize, *, details=False):
    """银行未核销款及独立票据单列。原票冲红、重开、作废各自在实际日期产生变动。"""
    lines = {}
    nets = defaultdict(lambda: money.ZERO)
    fields = {
        "finance.income": ("id", "project_id", "settlement_no", "business_period_month", "status_code"),
        "finance.receipt": (
            "id",
            "project_id",
            "collection_amount",
            "occurred_at",
            "financial_record_key",
            "status_code",
        ),
        "finance.receivable": (
            "id",
            "settlement_feedback_id",
            "balance",
            "movements",
            "kind",
            "amount",
            "effective_on",
            "receipt_id",
            "status_code",
            "recognized_on",
        ),
        "finance.invoice": (
            "id",
            "gross_amount",
            "issued_on",
            "cancellation_on",
            "exception_kind",
            "exception_origin_id",
            "settlement_feedback_id",
            "status_code",
        ),
    }
    for resource, required in fields.items():
        authorize(resource, Ownership(department_id=project.department_id), required)

    def line(source):
        key = source.feedback_key
        authorize("finance.income", source, fields["finance.income"])
        if key not in lines:
            lines[key] = {
                "settlement_no": source.financial_record_key,
                "business_month": source.business_period_month.isoformat(),
                "matched_cash": money.ZERO,
                "net_invoiced": money.ZERO,
                "month_invoiced": money.ZERO,
                "closing_balance": money.ZERO,
                "receipt_ids": set(),
                "invoice_ids": set(),
                "receivable_ids": set(),
                "review": False,
            }
        return lines[key]

    for source in with_current_settlement_feedback(
        SettlementFeedback.objects.filter(
            project=project, feedback_kind_code="SETTLEMENT", business_period_month__lte=end
        )
    ):
        line(source)
    cutoff = datetime.combine(end, time.max, ZoneInfo("Asia/Shanghai"))
    cash = with_current_settlement_feedback(
        SettlementFeedback.objects.filter(
            project=project, feedback_kind_code__in=("COLLECTION", "REFUND"), occurred_at__lte=cutoff
        )
    )
    refund_month = unidentified_refund = money.ZERO
    for source in cash:
        authorize("finance.receipt", source, fields["finance.receipt"])
        value = source.collection_amount
        if value is None:
            return None
        if source.feedback_kind_code == "REFUND":
            value = -abs(value)
            if localdate(source.occurred_at) >= month:
                refund_month -= value
        receipt_key = (
            source.related_financial_record_key
            if source.feedback_kind_code == "REFUND"
            else source.financial_record_key
        )
        if receipt_key:
            nets[receipt_key.casefold()] += value
        elif source.feedback_kind_code == "REFUND":
            unidentified_refund -= value
        else:
            return None
    debts = (
        Receivable.objects.filter(project=project, status_code="CONFIRMED")
        .filter(Q(opening_as_of__lte=end) | Q(opening_as_of__isnull=True, recognized_on__lte=end))
        .select_related("settlement_feedback")
    )
    linked = {}
    unlinked_balance = money.ZERO
    for debt in _dated(debts, end):
        authorize("finance.receivable", debt, fields["finance.receivable"])
        balance = Decimal(receivable_payload(debt, end)["balance"])
        if debt.settlement_feedback_id:
            entry = line(debt.settlement_feedback)
            entry["receivable_ids"].add(debt.pk)
            entry["closing_balance"] += balance
            linked[debt.pk] = entry
        else:
            unlinked_balance += balance
    uses = defaultdict(lambda: money.ZERO)
    matched_by_receipt = defaultdict(lambda: money.ZERO)
    involved = defaultdict(set)
    for movement in ReceivableAllocation.objects.filter(receivable__in=debts, effective_on__lte=end).select_related(
        "receipt", "receivable__settlement_feedback"
    ):
        value = movement.amount if movement.kind == "ALLOCATE" else -movement.amount
        key = movement.receipt.financial_record_key.casefold()
        uses[key] += value
        if movement.receivable_id in linked:
            entry = linked[movement.receivable_id]
            matched_by_receipt[key] += value
            entry["matched_cash"] += value
            entry["receipt_ids"].add(movement.receipt_id)
            involved[key].add(movement.receivable.settlement_feedback.feedback_key)
    for key, total in uses.items():
        if total > nets[key]:
            for settlement_key in involved[key]:
                lines[settlement_key]["review"] = True
    newer = Invoice.objects.filter(
        invoice_key=OuterRef("invoice_key"), status_code="CONFIRMED", revision_no__gt=OuterRef("revision_no")
    )
    invoices = list(
        Invoice.objects.filter(~Exists(newer), project=project, status_code="CONFIRMED").select_related(
            "exception_origin", "settlement_feedback", "cancellation_feedback"
        )
    )
    by_key = {i.invoice_key: i for i in invoices}
    independent = money.ZERO
    for invoice in invoices:
        events = [
            (
                invoice.issued_on,
                -invoice.gross_amount if invoice.exception_kind == "CREDIT" else invoice.gross_amount,
            )
        ]
        if invoice.exception_kind == "REPLACE" and invoice.cancellation_on and invoice.cancellation_feedback_id:
            events.append((invoice.cancellation_on, invoice.cancellation_feedback.invoice_amount))
        events = [(day, value) for day, value in events if day and day <= end]
        if not events:
            continue
        root = invoice
        visited = set()
        while root.exception_origin_id:
            if root.invoice_key in visited or root.exception_origin.invoice_key not in by_key:
                return None
            visited.add(root.invoice_key)
            root = by_key[root.exception_origin.invoice_key]
        authorize("finance.invoice", invoice, fields["finance.invoice"])
        net = money.sum_money(value for _, value in events)
        if not root.settlement_feedback_id:
            independent += net
            continue
        entry = line(root.settlement_feedback)
        entry["invoice_ids"].add(invoice.pk)
        entry["net_invoiced"] += net
        entry["month_invoiced"] += money.sum_money(value for day, value in events if day >= month)
    total = money.ZERO
    rows = []
    for entry in lines.values():
        pending = max(money.ZERO, entry["matched_cash"] - entry["net_invoiced"])
        total += pending
        if details:
            rows.append(
                {
                    **{
                        k: money.fmt(v) if isinstance(v, Decimal) else sorted(v) if isinstance(v, set) else v
                        for k, v in entry.items()
                    },
                    "received_unbilled": None if entry["review"] else money.fmt(pending),
                }
            )
    return {
        "received_unbilled": None if any(r["review"] for r in lines.values()) else money.fmt(total),
        "unmatched_cash": money.fmt(
            sum((max(money.ZERO, net - matched_by_receipt[key]) for key, net in nets.items()), money.ZERO)
        ),
        "cash_to_review": money.fmt(
            unidentified_refund + sum((max(money.ZERO, uses[key] - net) for key, net in nets.items()), money.ZERO)
        ),
        "independent_invoiced": money.fmt(independent),
        "unlinked_balance": money.fmt(unlinked_balance),
        "month_refunds": money.fmt(refund_month),
        "rows": rows,
    }
