import unittest
from decimal import Decimal

from apps.finance.services.operating_report import Evidence, build_operating_preview


class CompanyOperatingPreviewTests(unittest.TestCase):
    def test_original_cost_is_not_added_to_project_allocations(self):
        result = build_operating_preview([
            Evidence("income", "close:42:income", Decimal("1000.00"), "confirmed"),
            Evidence("labor", "hr:42", Decimal("360.00"), "confirmed"),
            Evidence("labor", "allocation:420", Decimal("300.00"), "confirmed", representation="allocation"),
            Evidence("labor", "allocation:421", Decimal("60.00"), "confirmed", representation="allocation"),
            Evidence("expense", "payment:50", Decimal("80.00"), "confirmed", "MANAGEMENT"),
        ], scope_complete=True)
        self.assertEqual(result["sections"]["labor"]["known_subtotal"], Decimal("360.00"))
        self.assertEqual(result["labor_ratio_pct"], Decimal("36.00"))
        self.assertEqual(result["known_expense_items"], {"MANAGEMENT": Decimal("80.00")})
        self.assertEqual(result["sections"]["expense"]["sources"][0]["source_key"], "payment:50")
        self.assertIsNone(result["company_total_cost"])
        self.assertIsNone(result["company_net_profit"])
        self.assertEqual(result["company_totals_status"], "pending_finance_policy")

    def test_zero_and_missing_do_not_collapse(self):
        result = build_operating_preview([
            Evidence("income", "close:1:income", Decimal("0.00"), "confirmed"),
            Evidence("expense", "payment:1", None, "missing", "MANAGEMENT"),
        ], scope_complete=True)
        self.assertEqual(result["sections"]["income"]["status"], "confirmed")
        self.assertEqual(result["sections"]["income"]["known_subtotal"], Decimal("0.00"))
        self.assertEqual(result["sections"]["expense"]["status"], "missing")
        self.assertIsNone(result["sections"]["expense"]["known_subtotal"])
        self.assertIsNone(result["labor_ratio_pct"])

    def test_missing_or_pending_labor_suppresses_ratio(self):
        for status, expected in [("missing", "partial"), ("pending", "pending")]:
            with self.subTest(status=status):
                result = build_operating_preview([
                    Evidence("income", "close:1:income", Decimal("1000.00"), "confirmed"),
                    Evidence("labor", "hr:1", Decimal("360.00"), "confirmed"),
                    Evidence("labor", "hr:2", None, status),
                ], scope_complete=True)
                self.assertEqual(result["sections"]["labor"]["status"], expected)
                self.assertEqual(result["sections"]["labor"]["known_subtotal"], Decimal("360.00"))
                self.assertIsNone(result["labor_ratio_pct"])

    def test_duplicates_and_unmapped_amounts_are_not_consolidated(self):
        result = build_operating_preview([
            Evidence("expense", "voucher:1", Decimal("80.00"), "confirmed", "MANAGEMENT"),
            Evidence("expense", "voucher:1", Decimal("80.00"), "confirmed", "SALES"),
            Evidence("expense", "voucher:2", Decimal("5.00"), "confirmed"),
            Evidence("expense", "voucher:3", Decimal("-10.00"), "confirmed", "MANAGEMENT"),
            Evidence("expense", "voucher:4", Decimal("0.001"), "confirmed", "MANAGEMENT"),
        ], scope_complete=True)
        expense = result["sections"]["expense"]
        self.assertEqual(expense["status"], "pending")
        self.assertEqual(expense["known_subtotal"], Decimal("-10.00"))
        self.assertEqual([row["reason"] for row in expense["sources"]],
                         ["duplicate_source", "duplicate_source", "unmapped_category", None, "invalid_amount"])

    def test_scope_completeness_is_not_inferred(self):
        result = build_operating_preview([
            Evidence("income", "close:1:income", Decimal("1000.00"), "confirmed"),
            Evidence("labor", "hr:1", Decimal("0.00"), "confirmed"),
        ])
        self.assertEqual(result["sections"]["income"]["status"], "partial")
        self.assertIsNone(result["labor_ratio_pct"])

    def test_explicit_zero_labor_and_nonzero_income_produces_zero_ratio(self):
        result = build_operating_preview([
            Evidence("income", "close:1:income", Decimal("1000.00"), "confirmed"),
            Evidence("labor", "hr:1", Decimal("0.00"), "confirmed"),
        ], scope_complete=True)
        self.assertEqual(result["labor_ratio_pct"], Decimal("0.00"))
