"""Integration coverage of approved-source fixtures; this is not an API test."""
from decimal import Decimal
from unittest import TestCase

from apps.finance.services.operating_report import Evidence, build_operating_preview
from apps.finance.tests.test_operating_expense_sources import DEC, collect, manual, payment


def run_preview(expenses):
    return build_operating_preview([
        Evidence("income", "CLOSE:10:income", Decimal("1000.00"), "confirmed"),
        Evidence("labor", "HR:42:2", Decimal("360.00"), "confirmed"),
        Evidence("labor", "ALLOC:420", Decimal("360.00"), "confirmed", representation="allocation"),
        *expenses,
    ], scope_complete=True)


class CompanyOperatingExpenseIntegrationTests(TestCase):
    def test_confirmation_retains_two_receipts_for_one_cash_amount(self):
        actual = payment()
        original = manual(pk=17,amount="40.00",voucher="BANK-A")
        original.reimbursement_payment_id, original.project_id, original.bearer_code = actual.pk, 2, "PROJECT"
        result = run_preview(collect(payments=[actual],manual_rows=[original]))
        section = result["sections"]["expense"]
        self.assertEqual(section["known_subtotal"],Decimal("40.00"))
        source, = section["sources"]
        self.assertEqual((source["source_key"],source["linked_manual_ids"]),("REIM-PAY-1",(17,)))

    def test_actual_paid_month_and_manual_original_feed_preview_once(self):
        payments = [payment(), payment(2, "60.00", DEC, "BANK-B")]
        manuals = [manual()]
        nov = run_preview(collect(payments=payments, manual_rows=manuals))
        dec = run_preview(collect(DEC, payments, manuals))
        self.assertEqual(nov["known_expense_items"], {
            "MGMT_DEVICE": Decimal("40.00"), "FIN_HANDLING": Decimal("20.00"),
        })
        self.assertEqual(dec["known_expense_items"], {"MGMT_DEVICE": Decimal("60.00")})
        self.assertEqual(nov["sections"]["expense"]["known_subtotal"], Decimal("60.00"))
        self.assertEqual(dec["sections"]["expense"]["known_subtotal"], Decimal("60.00"))
        self.assertEqual(nov["labor_ratio_pct"], Decimal("36.00"))
        self.assertIsNone(nov["company_total_cost"])
        self.assertIsNone(nov["company_net_profit"])

    def test_unresolved_cross_source_overlap_and_mapping_missing_are_visible(self):
        ambiguous = manual(voucher=" BANK-A ")
        unmapped = payment(2, "30.00", voucher="BANK-C", category="UNMAPPED")
        result = run_preview(collect(payments=[payment(), unmapped], manual_rows=[ambiguous]))
        expense = result["sections"]["expense"]
        self.assertEqual(expense["status"], "pending")
        self.assertIsNone(expense["known_subtotal"])
        self.assertEqual(result["known_expense_items"], {})
        self.assertEqual({issue for row in expense["sources"] for issue in row["issues"]},
                         {"same_voucher_needs_review", "expense_mapping_missing"})
        for row in expense["sources"]:
            self.assertIsNone(row["used_amount"])
            self.assertNotIn("voucher", row)
            self.assertNotIn("original_amount", row)

    def test_manual_correction_trace_uses_adopted_physical_row(self):
        original = manual()
        draft = manual(2, "25.00", revision=2, confirmed=False)
        before = run_preview(collect(manual_rows=[original, draft]))["sections"]["expense"]["sources"][0]
        original.newer_confirmed = True
        draft.confirmed_at = DEC
        after = run_preview(collect(manual_rows=[original, draft]))["sections"]["expense"]["sources"][0]
        self.assertEqual(before["source_key"], after["source_key"])
        self.assertEqual((before["source_id"], before["revision_no"], before["used_amount"]),
                         (1, 1, Decimal("20.00")))
        self.assertEqual((after["source_id"], after["revision_no"], after["used_amount"]),
                         (2, 2, Decimal("25.00")))
