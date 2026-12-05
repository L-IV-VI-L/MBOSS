"""FIN-15/16 expense evidence for an authorized operating-report preview.

Only call with records whose row and source-field visibility has already been
checked. This service neither selects a report's scope nor grants access.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import unicodedata


@dataclass(frozen=True)
class ExpenseEvidence:
    source_key: str
    source_kind: str
    source_id: int
    period_month: date
    item_code: str | None
    amount: Decimal | None
    original_amount: Decimal
    original_category: tuple[str, ...]
    bearer_code: str
    entity: str
    voucher: str
    voucher_line: int
    project_id: int | None
    department_id: int | None
    approval_id: int | None = None
    payment_event_id: int | None = None
    paid_on: date | None = None
    revision_no: int | None = None
    project_expense_category: str | None = None
    project_expense_input_id: int | None = None
    project_allocation_id: int | None = None
    linked_manual_ids: tuple[int, ...] = ()
    linked_allocation_ids: tuple[int, ...] = ()
    mapping_id: int | None = None
    status: str = "confirmed"
    issues: tuple[str, ...] = ()
    overlap_source_keys: tuple[str, ...] = ()
    section: str = "expense"
    representation: str = "original"


def normalized_voucher(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _manual_key(row):
    # Same physical voucher line across revisions and months; digest keeps the bounded key stable.
    payload = json.dumps((row.entity_name, row.voucher_no, row.voucher_line), ensure_ascii=False)
    return "MANUAL-EXP:" + sha256(payload.encode()).hexdigest()


def _pending(row, code):
    return replace(row, amount=None, status="pending", issues=(*row.issues, code))


def _reimbursement(payment, map_item):
    approval = payment.approval
    snapshot = approval.snapshot if isinstance(approval.snapshot, dict) else {}
    lines = snapshot.get("lines")
    matches = [line for line in lines if isinstance(line, dict) and line.get("line_no") == payment.line_no] if isinstance(lines, list) else []
    line = matches[0] if len(matches) == 1 else {}
    entity = snapshot.get("company_name")
    entity = entity if isinstance(entity, str) else ""
    category = (payment.category_code, payment.subcategory_code)
    month = payment.paid_on.replace(day=1)
    item = map_item("reimbursement", category, month)
    row = ExpenseEvidence(
        source_key=f"REIM-PAY-{payment.pk}", source_kind="reimbursement", source_id=payment.pk,
        period_month=month, item_code=item, amount=payment.paid_amount, original_amount=payment.paid_amount,
        original_category=category, bearer_code=payment.assignment, entity=entity,
        voucher=payment.payment_reference, voucher_line=payment.line_no, project_id=line.get("project_id"),
        department_id=snapshot.get("department_id"), approval_id=payment.approval_id,
        payment_event_id=payment.payment_event_id, paid_on=payment.paid_on,
        project_expense_category=payment.expense_category_code,
        project_expense_input_id=payment.expense_input_id, project_allocation_id=payment.allocation_id,
    )
    if (approval.resource, approval.action, approval.to_state) != ("finance.reimbursement", "general_approve", "APPROVED") or (
        not entity or not line or (line.get("category_code"), line.get("subcategory_code")) != category
    ):
        row = _pending(row, "approval_source_needs_review")
    return row


def _manual(row, map_item):
    category = (row.expense_subject,)
    return ExpenseEvidence(
        source_key=_manual_key(row), source_kind="manual", source_id=row.pk, period_month=row.period_month,
        item_code=map_item("manual", category, row.period_month), amount=row.amount, original_amount=row.amount,
        original_category=category, bearer_code=row.bearer_code, entity=row.entity_name,
        voucher=row.voucher_no, voucher_line=row.voucher_line, project_id=row.project_id,
        department_id=row.department_id, revision_no=row.revision_no,
        project_expense_input_id=row.project_expense_id, project_allocation_id=row.rent_allocation_id,
    )


def _same_payment_portion(manual, receipt, payment):
    """公司取整笔，项目取直接实付或该项目已确认份额。按原单核验当时及当前分摊。"""
    if (receipt.status != "confirmed" or receipt.period_month != manual.period_month
            or normalized_voucher(receipt.entity) != normalized_voucher(manual.entity_name)):
        return False
    if receipt.bearer_code == "SHARED":
        from .payments import project_share_amount
        frozen = manual.matched_allocation
        return (manual.bearer_code == "PROJECT" and receipt.project_id is None and frozen is not None
                and frozen.expense_input_id == payment.expense_input_id
                and payment.allocation is not None and payment.allocation.expense_input_id == payment.expense_input_id
                and project_share_amount(frozen, manual.project_id) == manual.amount
                and project_share_amount(payment.allocation, manual.project_id) == manual.amount)
    if receipt.bearer_code == "COMPANY":
        return manual.bearer_code == "COMPANY" and receipt.project_id is None and receipt.original_amount == manual.amount
    return (receipt.bearer_code == "DIRECT" and manual.bearer_code == "PROJECT"
            and receipt.project_id == manual.project_id and receipt.original_amount == manual.amount)


def collect_expense_evidence(*, period_month, reimbursements, manual_versions, map_item):
    """Produce normalized rows for one month, with no implicit mapping or precedence.

    Pass approved mapping callable as (source_kind, original_category, month) -> item code
    or None, and one consistent authorized candidate universe for both sources (including
    relevant adjacent months). For manual versions, preserve the newer_confirmed annotation
    from manual_expenses.rows(); it must be computed before scoping rows or months.
    Reimbursement originals are for an original-amount report: linked PM allocations are
    trace evidence here, not an extra amount or per-project representation.
    """
    if type(period_month) is not date or period_month.day != 1:
        raise ValueError("period_month must be the first day of the business month")
    payments = {payment.pk:payment for payment in reimbursements}
    receipts = {key:_reimbursement(payment,map_item) for key,payment in payments.items()}
    cash = dict(receipts)
    originals = []
    for manual in manual_versions:
        if not manual.confirmed_at or manual.newer_confirmed:
            continue
        payment_id = manual.reimbursement_payment_id
        if not payment_id:
            originals.append(_manual(manual,map_item))
            continue
        receipt = cash.get(payment_id)
        if receipt and _same_payment_portion(manual, receipts[payment_id], payments[payment_id]):
            versions = receipt.linked_allocation_ids
            if receipt.bearer_code == "SHARED" and manual.matched_allocation_id not in versions:
                versions = (*versions, manual.matched_allocation_id)
            cash[payment_id] = replace(receipt, linked_manual_ids=(*receipt.linked_manual_ids, manual.pk),
                                       linked_allocation_ids=versions)
        else:
            # 上游未提供可读的实付，保留待核凭据，不能把补录再作为独立金额采用。
            originals.append(_pending(_manual(manual,map_item), "linked_payment_needs_review"))
            if receipt and "linked_payment_needs_review" not in receipt.issues:
                cash[payment_id] = _pending(receipt, "linked_payment_needs_review")
    evidence = [*cash.values(), *originals]
    groups = defaultdict(lambda: defaultdict(set))
    def candidate(row):
        return normalized_voucher(row.entity), normalized_voucher(row.voucher)
    for row in evidence:
        key = candidate(row)
        if all(key):
            groups[key][row.source_kind].add(row.source_key)
    result = []
    for row in evidence:
        if row.period_month != period_month:
            continue
        if not row.item_code:
            row = _pending(row, "expense_mapping_missing")
        if row.bearer_code == "UNASSIGNED":
            row = _pending(row, "expense_bearer_pending")
        other_kind = "manual" if row.source_kind == "reimbursement" else "reimbursement"
        overlap = groups.get(candidate(row), {}).get(other_kind)
        if overlap:
            row = replace(_pending(row, "same_voucher_needs_review"), overlap_source_keys=tuple(sorted(overlap)))
        result.append(row)
    return tuple(result)
