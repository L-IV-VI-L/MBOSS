"""DB regression for the effective-receipt selector at the Beijing month boundary."""
from datetime import date, datetime, timezone
from decimal import Decimal

from django.test import TestCase

from apps.finance.services.company_cash_preview import (
    build_company_cash_preview, receipt_candidate_from_feedback,
)
from apps.finance.tests.test_receivables import ReceivableFixtures
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import (
    confirm_settlement_feedback, record_settlement_feedback, with_current_settlement_feedback,
)


NOV = date(2026, 11, 1)
DEC = date(2026, 12, 1)


class CompanyCashEffectiveReceiptTests(ReceivableFixtures, TestCase):
    def test_confirmed_receipt_correction_moves_month_without_moving_settlement(self):
        project, _ = self.create_projects()

        def record(kind, key, occurred_at, *, previous=None, **amounts):
            return record_settlement_feedback(
                project_id=project.pk,
                feedback_key=key,
                business_period_month=NOV,
                settlement_period_month=NOV,
                feedback_kind_code=kind,
                financial_record_key=key,
                occurred_at=occurred_at,
                source_record_key=key,
                source_version_key="2" if previous else "1",
                supersedes_id=previous.pk if previous else None,
                correction_reason="更正实际到账时点" if previous else None,
                **amounts,
            )

        before_cutoff = datetime(2026, 11, 30, 15, 59, 59, tzinfo=timezone.utc)
        at_cutoff = datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc)
        settlement = confirm_settlement_feedback(record(
            "SETTLEMENT", "CASH-PREVIEW-SETTLEMENT", before_cutoff,
            recognized_income_amount="1000.00", settlement_amount="1000.00",
        ).pk)
        original = confirm_settlement_feedback(record(
            "COLLECTION", "CASH-PREVIEW-RECEIPT", before_cutoff, collection_amount="1000.00",
        ).pk)
        correction = record(
            "COLLECTION", "CASH-PREVIEW-RECEIPT", at_cutoff,
            previous=original, collection_amount="1000.00",
        )

        def company_income(month):
            effective = with_current_settlement_feedback(SettlementFeedback.objects.filter(
                project=project, feedback_kind_code="COLLECTION",
            ))
            receipts = [receipt_candidate_from_feedback(
                row, subject_code="DEMO", included_in_income=True, currency_code="CNY",
            ) for row in effective]
            return build_company_cash_preview(
                subject_code="DEMO", period_month=month, receipts=receipts, cost_sources=[],
                operating_items={"OPERATING"}, nonoperating_items={"NONOP"}, scope_complete=True,
            )["sections"]["income"]

        nov = company_income(NOV)
        self.assertEqual(nov["known_subtotal"], Decimal("1000.00"))
        self.assertEqual([source["source_id"] for source in nov["sources"]], [original.pk])
        self.assertEqual(company_income(DEC)["status"], "missing")

        confirm_settlement_feedback(correction.pk)
        nov, dec = company_income(NOV), company_income(DEC)
        self.assertIsNone(nov["known_subtotal"])
        self.assertEqual(nov["status"], "missing")
        self.assertEqual(dec["known_subtotal"], Decimal("1000.00"))
        self.assertEqual([(source["source_id"], source["revision_no"]) for source in dec["sources"]],
                         [(correction.pk, 2)])
        current_settlement = with_current_settlement_feedback(SettlementFeedback.objects.filter(
            project=project, feedback_kind_code="SETTLEMENT", business_period_month=NOV,
        )).get()
        self.assertEqual(current_settlement.pk, settlement.pk)
        self.assertEqual(current_settlement.recognized_income_amount, Decimal("1000.00"))
