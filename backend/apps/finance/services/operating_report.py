"""Source-traceable company operating preview; does not publish accounting totals."""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
SECTIONS = {"income", "labor", "expense"}
STATES = {"confirmed", "missing", "pending"}
REPRESENTATIONS = {"original", "allocation"}


@dataclass(frozen=True)
class Evidence:
    section: str
    source_key: str
    amount: Decimal | None
    status: str
    item_code: str | None = None
    representation: str = "original"
    source_kind: str | None = None
    source_id: int | None = None
    revision_no: int | None = None
    issues: tuple[str, ...] = ()


def build_operating_preview(evidence, *, scope_complete=False):
    """Build only an original-source preview for a single preauthorized scope.

    The caller must select one subject/month and the same scope for every input,
    authorize every detail, and explicitly assert scope completeness. An empty
    section remains missing; a confirmed zero therefore requires actual evidence.
    Allocations are ignored because their original amounts belong in this scope.
    Unresolved included sources do not affect known subtotals or the labor ratio.
    """
    selected = []
    for row in evidence:
        if row.section not in SECTIONS or row.status not in STATES:
            raise ValueError("Unknown operating report section or status")
        if row.representation not in REPRESENTATIONS or not row.source_key:
            raise ValueError("Source identity and representation are required")
        if row.representation == "original":
            selected.append(row)

    counts = Counter(row.source_key for row in selected)
    result = {
        section: {"known_subtotal": None, "status": "missing", "sources": []}
        for section in sorted(SECTIONS)
    }
    expense_items = {}
    for row in selected:
        amount = row.amount
        status = row.status
        reason = None
        if counts[row.source_key] != 1:
            status, reason = "pending", "duplicate_source"
        elif status == "confirmed":
            if (
                not isinstance(amount, Decimal)
                or not amount.is_finite()
                or abs(amount) >= Decimal("1e16")
                or amount != amount.quantize(CENT)
            ):
                status, reason = "pending", "invalid_amount"
            elif row.section == "expense" and not row.item_code:
                status, reason = "pending", "unmapped_category"

        group = result[row.section]
        group["sources"].append({
            "source_key": row.source_key,
            "item_code": row.item_code,
            "status": status,
            "used_amount": amount if status == "confirmed" else None,
            "reason": reason,
            "source_kind": getattr(row, "source_kind", None),
            "source_id": getattr(row, "source_id", None),
            "revision_no": getattr(row, "revision_no", None),
            "issues": getattr(row, "issues", ()),
        })
        if getattr(row, "linked_manual_ids", ()):
            group["sources"][-1]["linked_manual_ids"] = row.linked_manual_ids
        if getattr(row, "linked_allocation_ids", ()):
            group["sources"][-1]["linked_allocation_ids"] = row.linked_allocation_ids
        if getattr(row, "mapping_id", None):
            group["sources"][-1]["mapping_id"] = row.mapping_id
        if status == "confirmed":
            prior = group["known_subtotal"]
            group["known_subtotal"] = amount if prior is None else prior + amount
            if row.section == "expense":
                expense_items[row.item_code] = expense_items.get(row.item_code, Decimal("0.00")) + amount

    for group in result.values():
        statuses = {row["status"] for row in group["sources"]}
        if "pending" in statuses:
            group["status"] = "pending"
        elif "confirmed" in statuses:
            group["status"] = "confirmed" if scope_complete and statuses == {"confirmed"} else "partial"

    income = result["income"]["known_subtotal"]
    ratio = None
    if result["income"]["status"] == result["labor"]["status"] == "confirmed" and income != 0:
        ratio = (result["labor"]["known_subtotal"] / income * 100).quantize(CENT, rounding=ROUND_HALF_UP)

    return {
        "basis": "original_source_preview",
        "sections": result,
        "known_expense_items": expense_items,
        "labor_ratio_pct": ratio,
        "company_total_cost": None,
        "company_net_profit": None,
        "company_totals_status": "pending_finance_policy",
    }
