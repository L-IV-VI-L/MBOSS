from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase

from apps.finance.services.company_cash_preview import (
    ScopedCompanySource, build_company_cash_preview, receipt_candidate_from_feedback,
)
from apps.finance.services.operating_report import Evidence


NOV = date(2026, 11, 1)
DEC = date(2026, 12, 1)


def receipt(pk=10, kind="COLLECTION", include=True, status="CONFIRMED"):
    row = SimpleNamespace(
        pk=pk, feedback_key=f"collection-{pk}", revision_no=2, status_code=status,
        feedback_kind_code=kind, collection_amount=Decimal("1000.00"),
        occurred_at=datetime(2026, 11, 30, 16, tzinfo=timezone.utc), business_period_month=NOV,
    )
    return receipt_candidate_from_feedback(row, subject_code="DEMO", included_in_income=include,
                                           currency_code="CNY")


def source(section, key, value, item=None, *, subject="DEMO", month=DEC):
    return ScopedCompanySource(subject, month, Evidence(section, key, Decimal(value), "confirmed", item))


def costs():
    return [
        source("labor", "HR:1:2", "360.00"),
        source("expense", "PAID:1", "80.00", "OPERATING"),
        source("expense", "MANUAL:1:2", "25.00", "NONOP"),
    ]


def preview(*, receipts=None, cost_sources=None, complete=True, month=DEC):
    return build_company_cash_preview(
        subject_code="DEMO", period_month=month, receipts=[receipt()] if receipts is None else receipts,
        cost_sources=costs() if cost_sources is None else cost_sources,
        operating_items={"OPERATING"}, nonoperating_items={"NONOP"}, scope_complete=complete,
    )


class CompanyCashBasisTests(TestCase):
    def test_november_settlement_december_local_cash_and_separate_nonoperating_expense(self):
        nov = preview(cost_sources=[], month=NOV)
        self.assertEqual(nov["sections"]["income"]["status"], "missing")
        result = preview()
        income = result["sections"]["income"]
        self.assertEqual(income["known_subtotal"], Decimal("1000.00"))
        self.assertEqual((income["sources"][0]["source_id"], income["sources"][0]["revision_no"]), (10, 2))
        self.assertEqual(result["company_operating_cost"], Decimal("440.00"))
        self.assertEqual(result["company_nonoperating_expense"], Decimal("25.00"))
        self.assertEqual(result["company_net_profit"], Decimal("535.00"))
        self.assertEqual(result["labor_ratio_pct"], Decimal("36.00"))

    def test_unrecognized_receipts_keep_calculations_pending(self):
        for other in (receipt(11, "REFUND", None), receipt(11, "SETTLEMENT"), receipt(11, status="DRAFT")):
            with self.subTest(other=other.fact_kind):
                result = preview(receipts=[receipt(), other])
                self.assertEqual(result["sections"]["income"]["status"], "pending")
                self.assertIsNone(result["company_net_profit"])
                self.assertIsNone(result["company_operating_cost"])

    def test_unapproved_cost_class_or_incomplete_scope_keeps_total_unconfirmed(self):
        for result in (
            preview(cost_sources=costs() + [source("expense", "X", "6.00", "UNKNOWN")]),
            preview(complete=False),
        ):
            self.assertIsNone(result["company_operating_cost"])
            self.assertIsNone(result["company_nonoperating_expense"])
            self.assertIsNone(result["company_net_profit"])
        self.assertIsNone(preview(complete=False)["labor_ratio_pct"])

    def test_scope_and_income_source_guards(self):
        for row in (
            source("expense", "X", "6.00", "OPERATING", subject="OTHER"),
            source("expense", "X", "6.00", "OPERATING", month=NOV),
            source("income", "SETTLEMENT", "1000.00"),
        ):
            with self.assertRaises(ValueError):
                preview(cost_sources=costs() + [row])

    def test_unapproved_non_income_receipt_exclusion_is_not_inferred(self):
        result = preview(receipts=[receipt(), receipt(11, include=False)])
        self.assertEqual(result["sections"]["income"]["known_subtotal"], Decimal("1000.00"))
        self.assertEqual(len(result["sections"]["income"]["sources"]), 1)
