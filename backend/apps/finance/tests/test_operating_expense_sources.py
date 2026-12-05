"""Unit coverage for FIN-15/16 preview evidence; no database state required."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as Record
from unittest import TestCase

from apps.finance.services.operating_expense_sources import collect_expense_evidence


NOV = date(2026, 11, 1)
DEC = date(2026, 12, 1)


def payment(pk=1, amount="40.00", paid_on=date(2026, 11, 30), voucher="BANK-A", category="DEVICE"):
    approval = Record(resource="finance.reimbursement", action="general_approve", to_state="APPROVED",
        snapshot={"company_name": "Demo Co", "department_id": 3,
                  "lines": [{"line_no": 7, "project_id": 2, "category_code": "MANAGEMENT",
                             "subcategory_code": category, "amount": "100.00"}]})
    return Record(pk=pk, approval=approval, approval_id=11, payment_event_id=100 + pk,
        line_no=7, paid_on=paid_on, paid_amount=Decimal(amount), payment_reference=voucher,
        category_code="MANAGEMENT", subcategory_code=category, assignment="DIRECT",
        expense_category_code="MANAGEMENT", expense_input_id=5, allocation_id=None)


def manual(pk=1, amount="20.00", month=NOV, revision=1, voucher="FEE-B",
           confirmed=True, replaced=False, entity="Demo Co", line=8):
    return Record(pk=pk, amount=Decimal(amount), period_month=month, expense_subject="HANDLING_FEE",
        entity_name=entity, voucher_no=voucher, voucher_line=line, revision_no=revision,
        confirmed_at=date(2026, 12, 1) if confirmed else None, newer_confirmed=replaced,
        bearer_code="COMPANY", department_id=None, project_id=None, project_expense_id=None, rent_allocation_id=None,
        reimbursement_payment_id=None)


MAP = {("reimbursement", ("MANAGEMENT", "DEVICE")): "MGMT_DEVICE",
       ("manual", ("HANDLING_FEE",)): "FIN_HANDLING"}


def mapping(kind, category, month):
    return MAP.get((kind, category))


def collect(period_month=NOV, payments=(), manual_rows=(), mapper=mapping):
    return collect_expense_evidence(period_month=period_month, reimbursements=payments,
                                    manual_versions=manual_rows, map_item=mapper)


class OperatingExpenseSourceTests(TestCase):
    def test_reimbursement_uses_actual_paid_month_and_original_amount_once(self):
        cash = [payment(), payment(2, "60.00", DEC, "BANK-B")]
        nov, = collect(payments=cash)
        dec, = collect(DEC, payments=cash)
        self.assertEqual((nov.amount, dec.amount), (Decimal("40"), Decimal("60")))
        self.assertEqual((nov.source_key, dec.source_key), ("REIM-PAY-1", "REIM-PAY-2"))
        self.assertEqual((dec.item_code, dec.approval_id, dec.voucher_line, dec.project_id, dec.department_id),
                         ("MGMT_DEVICE", 11, 7, 2, 3))
        self.assertEqual((dec.paid_on, dec.project_expense_input_id), (DEC, 5))

    def test_unconfirmed_manual_revision_keeps_old_month_then_switches_on_confirm(self):
        old = manual()
        draft = manual(2, "25.00", DEC, 2, confirmed=False)
        earlier, = collect(manual_rows=[old, draft])
        self.assertEqual(collect(DEC, manual_rows=[old, draft]), ())
        old.newer_confirmed = True
        draft.confirmed_at = DEC
        self.assertEqual(collect(manual_rows=[old, draft]), ())
        later, = collect(DEC, manual_rows=[old, draft])
        self.assertEqual((earlier.source_key, later.revision_no, later.amount),
                         (later.source_key, 2, Decimal("25")))

    def test_same_entity_voucher_across_sources_is_reviewed_without_precedence(self):
        paid = payment()
        later_manual = manual(month=DEC, voucher=" BANK-A ", entity="Ｄｅｍｏ Co")
        for month in (NOV, DEC):
            row, = collect(month, [paid], [later_manual])
            self.assertEqual((row.amount, row.status), (None, "pending"))
            self.assertEqual(row.issues, ("same_voucher_needs_review",))
            self.assertEqual(len(row.overlap_source_keys), 1)
        self.assertEqual(collect(payments=[paid], manual_rows=[manual(voucher="BANK-A", entity="Another Co")])[0].status,
                         "confirmed")

    def test_mapping_conflict_and_unassigned_not_counted(self):
        flagged = payment()
        flagged.assignment = "UNASSIGNED"
        flagged.approval.snapshot["lines"][0]["subcategory_code"] = "OTHER"
        row, = collect(payments=[flagged], mapper=lambda *args: None)
        self.assertEqual((row.amount, row.status, row.original_amount), (None, "pending", Decimal("40")))
        self.assertEqual(row.issues, ("approval_source_needs_review", "expense_mapping_missing", "expense_bearer_pending"))
