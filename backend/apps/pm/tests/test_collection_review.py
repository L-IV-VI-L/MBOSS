"""核对财务反馈的跨月、精确单号、历史以及缺值与零。"""

import re
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase, override_settings

from apps.org.models import Department
from apps.pm.models import Client, Project
from apps.pm.services.finance_inputs import (
    confirm_monthly_finance_input, confirm_settlement_feedback, record_monthly_finance_input, record_settlement_feedback,
)


URL = "/api/preview/operating/collection-review/"
NOV = date(2026, 11, 1)
DEC = date(2026, 12, 1)


@override_settings(ROOT_URLCONF="apps.pm.tests.finance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
class CollectionReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="collection", name="结算核对部门")
        client = Client.objects.create(client_code="C2026110001", code_month=NOV, sequence_no=1, name="样例客户",
                                       create_request_key="collection-client", create_request_fingerprint="c" * 64)
        cls.project, cls.other = [Project.objects.create(
            client=client, department=department, code_month=NOV, starts_on=NOV, sequence_no=index,
            project_code=f"P202611{index:04d}", name=f"品牌 {index}", create_request_key=f"collection-project-{index}",
            create_request_fingerprint="p" * 64,
        ) for index in (1, 2)]

    def feedback(self, key, document, kind, *, business=NOV, settlement=DEC, previous=None, confirm=True, **fields):
        row = record_settlement_feedback(
            project_id=fields.pop("project_id", self.project.pk), feedback_key=key, financial_record_key=document,
            business_period_month=business, settlement_period_month=settlement, feedback_kind_code=kind,
            occurred_at=datetime(settlement.year, settlement.month, 15, tzinfo=ZoneInfo("Asia/Shanghai")), source_record_key=key,
            source_version_key=str(previous.revision_no + 1) if previous else "1", supersedes_id=previous.pk if previous else None,
            correction_reason="财务更正确认资料" if previous else None, **fields,
        )
        return confirm_settlement_feedback(row.pk) if confirm else row

    def get(self, path, params, **extra):
        database = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(database))):
            return self.client.get(path, params, **extra)

    def report(self, **params):
        response = self.get(URL, {"project_id": self.project.pk, "period_month": NOV, **params})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_explicit_unique_same_brand_links_can_cross_month_without_merging_feedback_amounts(self):
        settlement = self.feedback("settlement", "SET-001", "SETTLEMENT", settlement=NOV, recognized_income_amount="200.00")
        invoice = self.feedback("invoice", "INV-001", "INVOICE", invoice_amount="200.00", related_financial_record_key="SET-001")
        collection = self.feedback("payment", "PAY-001", "COLLECTION", collection_amount="72.50", related_financial_record_key="SET-001")
        refund = self.feedback("refund", "REF-001", "REFUND", collection_amount="0.00", related_financial_record_key="PAY-001")
        self.feedback("unconfirmed", "PAY-002", "COLLECTION", collection_amount="5.00", confirm=False)
        self.feedback("other-same-doc", "SET-001", "SETTLEMENT", project_id=self.other.pk, recognized_income_amount="80.00")
        planned = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.project.pk, period_month=NOV, source_record_key="monthly-plan", source_version_key="1",
            expected_collection_on=date(2026, 12, 22),
        ).pk)

        report = self.report()
        self.assertEqual(report["total_count"], 4)
        self.assertEqual(report["expected_collection"], {"id": planned.pk, "revision_no": 1, "expected_collection_on": "2026-12-22"})
        rows = {row["id"]: row for row in report["items"]}
        self.assertEqual((rows[settlement.pk]["link_status"], rows[settlement.pk]["settlement_amount"]), ("NOT_REQUIRED", None))
        self.assertEqual((rows[invoice.pk]["invoice_amount"], rows[invoice.pk]["linked_feedback"]["id"]), ("200.00", settlement.pk))
        self.assertEqual((rows[collection.pk]["collection_amount"], rows[collection.pk]["linked_feedback"]["settlement_period_month"]),
                         ("72.50", NOV.isoformat()))
        self.assertEqual((rows[refund.pk]["collection_amount"], rows[refund.pk]["linked_feedback"]["id"]), ("0.00", collection.pk))
        december = self.report(period_month=DEC, month_basis="SETTLEMENT", kind="COLLECTION", link_status="MATCHED")
        self.assertIsNone(december["expected_collection"])
        self.assertEqual([row["id"] for row in december["items"]], [collection.pk])
        self.assertEqual(self.report(period_month=DEC)["total_count"], 0)

    def test_unlinked_missing_and_ambiguous_never_select_a_candidate(self):
        self.feedback("settlement-a", "same-number", "SETTLEMENT", settlement_amount="1.00")
        self.feedback("settlement-b", "same-number", "SETTLEMENT", settlement_amount="2.00")
        self.feedback("other", "brand-outside", "SETTLEMENT", project_id=self.other.pk, settlement_amount="3.00")
        self.feedback("unconfirmed", "awaiting-approval", "SETTLEMENT", settlement_amount="4.00", confirm=False)
        expected = {}
        for number, reference, state in (
            (1, "same-number", "AMBIGUOUS"), (2, "brand-outside", "MISSING"), (3, "awaiting-approval", "MISSING"),
            (4, None, "UNLINKED"), (5, "SAME-NUMBER", "MISSING"), (6, "Receipt-6", "MISSING"),
        ):
            row = self.feedback(f"receipt-{number}", f"Receipt-{number}", "COLLECTION", collection_amount="0",
                                related_financial_record_key=reference)
            expected[row.pk] = state
        report = self.report(kind="COLLECTION")
        self.assertEqual({row["id"]: row["link_status"] for row in report["items"]}, expected)
        self.assertTrue(all(row["linked_feedback"] is None for row in report["items"]))
        self.assertEqual(self.report(kind="COLLECTION", link_status="MISSING")["total_count"], 4)

    def test_current_confirmed_selection_precedes_filters_and_history_keeps_old_physical_version(self):
        old = self.feedback("versioned", "PAY-V", "COLLECTION", collection_amount="72.50", source_reference="旧版财务交接")
        draft = self.feedback("versioned", "PAY-V", "COLLECTION", collection_amount="88.25", business=DEC, previous=old, confirm=False)
        self.assertEqual([row["id"] for row in self.report()["items"]], [old.pk])
        detail_url = f"{URL}{old.pk}/"
        self.assertEqual(self.get(f"{URL}{draft.pk}/", {"project_id": self.project.pk}).status_code, 404)
        confirm_settlement_feedback(draft.pk)
        self.assertEqual(self.report()["items"], [])
        self.assertEqual([row["id"] for row in self.report(period_month=DEC)["items"]], [draft.pk])
        detail = self.get(detail_url, {"project_id": self.project.pk}).json()
        self.assertEqual((detail["id"], detail["collection_amount"], detail["source_reference"], detail["is_current"]),
                         (old.pk, "72.50", "旧版财务交接", False))
        self.assertEqual([row["id"] for row in detail["history"]], [draft.pk, old.pk])
        self.assertEqual(self.get(detail_url, {"project_id": self.other.pk}).status_code, 404)
        self.assertEqual(self.get(URL, {"project_id": self.project.pk, "period_month": NOV}, REMOTE_ADDR="192.0.2.5").status_code, 404)
        self.assertEqual(self.get(URL, {"project_id": self.project.pk, "period_month": NOV, "month_basis": "DATE"}).status_code, 400)
