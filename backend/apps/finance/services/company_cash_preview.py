"""Company-only cash receipt policy; never use project settlement income here."""
from dataclasses import dataclass, replace
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal

from .operating_report import Evidence, build_operating_preview


@dataclass(frozen=True)
class CompanyReceipt:
    """Preauthorized fact of a receipt candidate; approval of inclusion is explicit."""

    subject_code: str
    receipt_id: int
    received_on: date
    amount: Decimal | None
    status_code: str
    fact_kind: str
    included_in_income: bool | None
    currency_code: str = ""
    feedback_key: str | None = None
    revision_no: int | None = None


def receipt_candidate_from_feedback(
    row, *, subject_code, included_in_income, currency_code,
):
    """Normalize an already-authorized latest effective PM feedback version.

    Collection eligibility, subject and currency must be established separately.
    Never take recognized income, settlement amount or settlement business month.
    """
    occurred = row.occurred_at
    if not isinstance(occurred, datetime) or occurred.utcoffset() is None:
        raise ValueError("Feedback must carry an aware timestamp")
    return CompanyReceipt(
        subject_code=subject_code, receipt_id=row.pk, feedback_key=row.feedback_key,
        revision_no=row.revision_no, received_on=occurred.astimezone(ZoneInfo("Asia/Shanghai")).date(),
        amount=row.collection_amount, status_code=row.status_code,
        fact_kind=row.feedback_kind_code, included_in_income=included_in_income,
        currency_code=currency_code,
    )


@dataclass(frozen=True)
class ScopedCompanySource:
    """Canonical subject established by the caller, not inferred from display names."""

    subject_code: str
    period_month: date
    evidence: object


def build_company_cash_preview(
    *, subject_code, period_month, receipts, cost_sources, operating_items,
    nonoperating_items, scope_complete=False,
):
    """Apply the agreed company-only cash basis with approved, disjoint cost classes.

    Callers must authorize the canonical subject and all fetched rows, and resolve
    what constitutes an includable receipt (e.g. non-revenue transfers or refunds).
    Do not infer full company coverage from a project's visible row set.
    """
    if not subject_code or type(period_month) is not date or period_month.day != 1:
        raise ValueError("A canonical subject and business month are required")
    operating_items = frozenset(operating_items)
    nonoperating_items = frozenset(nonoperating_items)
    if not operating_items or not nonoperating_items or operating_items & nonoperating_items:
        raise ValueError("Approved operating and non-operating categories must be disjoint")

    evidence = []
    for receipt in receipts:
        if receipt.subject_code != subject_code:
            raise ValueError("Mixed company subjects")
        if type(receipt.received_on) is not date:
            raise ValueError("Receipt needs a local business date, not a timestamp")
        if receipt.received_on.replace(day=1) != period_month:
            continue
        if receipt.included_in_income is False:
            continue
        ok = (
            receipt.included_in_income is True
            and receipt.status_code == "CONFIRMED"
            and receipt.fact_kind == "COLLECTION"
            and receipt.currency_code == "CNY"
            and isinstance(receipt.amount, Decimal)
            and receipt.amount.is_finite()
            and receipt.amount >= 0
        )
        evidence.append(Evidence(
            section="income", source_key=f"RECEIPT:{receipt.feedback_key or receipt.receipt_id}",
            source_kind="pm.settlement_feedback", source_id=receipt.receipt_id, revision_no=receipt.revision_no,
            amount=receipt.amount if ok else None, status="confirmed" if ok else "pending",
        ))

    for source in cost_sources:
        if source.subject_code != subject_code or source.period_month != period_month:
            raise ValueError("Mixed company subjects or cost months")
        row = source.evidence
        if row.section not in {"labor", "expense"}:
            raise ValueError("Company income must come from receipt facts")
        if row.section == "expense" and row.item_code not in operating_items | nonoperating_items:
            row = replace(row, item_code=None)
        evidence.append(row)

    result = build_operating_preview(evidence, scope_complete=scope_complete)
    result.update(
        basis="actual_receipt_month",
        company_operating_cost=None,
        company_nonoperating_expense=None,
        company_totals_status="pending_coverage",
    )
    income, labor, expense = (result["sections"][k] for k in ("income", "labor", "expense"))
    if income["status"] == labor["status"] == expense["status"] == "confirmed":
        by_item = result["known_expense_items"]
        zero = Decimal("0.00")
        operating_cost = labor["known_subtotal"] + sum((by_item.get(k, zero) for k in operating_items), zero)
        nonoperating_expense = sum((by_item.get(k, zero) for k in nonoperating_items), zero)
        result.update(
            company_operating_cost=operating_cost,
            company_nonoperating_expense=nonoperating_expense,
            company_net_profit=income["known_subtotal"] - operating_cost - nonoperating_expense,
            company_totals_status="complete_preview",
        )
    return result
