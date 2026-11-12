"""项目财务来源的类型、回放、防重和修订。"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, Project
from apps.pm.services.finance_inputs import (
    confirm_expense_input,
    confirm_monthly_finance_input,
    confirm_settlement_feedback,
    record_expense_input,
    record_monthly_finance_input,
    record_settlement_feedback,
)


class FinanceInputTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.business_month = date(2026, 10, 1)
        cls.settlement_month = date(2026, 11, 1)
        cls.occurred_at = datetime(2026, 12, 2, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.department = Department.objects.create(code="finance", name="示例财务")
        client = Client.objects.create(
            client_code="C2026100001", code_month=cls.business_month, sequence_no=1, create_request_key="fi-client",
            create_request_fingerprint="a" * 64, name="财务客户",
        )
        cls.project, cls.other_project = [Project.objects.create(
            client=client, project_code=f"P202610{number:04d}", code_month=cls.business_month, sequence_no=number,
            create_request_key=f"fi-project-{number}", create_request_fingerprint="b" * 64,
            name=f"财务项目{number}", department=cls.department, starts_on=cls.business_month,
        ) for number in (1, 2)]

    def _feedback(self, **changes):
        return record_settlement_feedback(**{
            "project_id": self.project.pk, "feedback_key": "receipt-1", "feedback_kind_code": "COLLECTION",
            "financial_record_key": "cash-1", "related_financial_record_key": "settlement-1",
            "source_record_key": "upstream-1", "source_version_key": "v1", "source_system_code": "FINANCE",
            "business_period_month": self.business_month, "settlement_period_month": self.settlement_month,
            "occurred_at": self.occurred_at, "collection_amount": "900.00", **changes,
        })

    def test_feedback_keeps_periods_and_types_and_deduplicates_source_globally(self):
        first = confirm_settlement_feedback(self._feedback().pk)
        self.assertEqual(self._feedback(collection_amount="900").pk, first.pk)
        self.assertEqual((first.business_period_month, first.settlement_period_month, first.occurred_at), (
            self.business_month, self.settlement_month, self.occurred_at,
        ))
        self.assertIsNone(first.settlement_amount)
        self.assertIsNone(first.invoice_amount)
        with self.assertRaises(ValidationError):
            self._feedback(project_id=self.other_project.pk, feedback_key="another")
        with self.assertRaises(ValidationError):
            self._feedback(invoice_amount="10")
        updated = confirm_settlement_feedback(self._feedback(
            source_version_key="v2", collection_amount="850", supersedes_id=first.pk, correction_reason="来源更正",
        ).pk)
        refund = confirm_settlement_feedback(self._feedback(
            feedback_key="refund-1", feedback_kind_code="REFUND", financial_record_key="refund-doc",
            source_record_key="upstream-refund", collection_amount="10",
        ).pk)
        self.assertEqual((updated.revision_no, updated.collection_amount), (2, Decimal("850")))
        self.assertEqual(refund.feedback_kind_code, "REFUND")
        first.refresh_from_db()
        self.assertEqual(first.collection_amount, Decimal("900"))

    def test_monthly_snapshot_preserves_missing_and_explicit_zero(self):
        keys = {"project_id": self.project.pk, "period_month": self.business_month, "source_record_key": "month-1"}
        empty = record_monthly_finance_input(**keys, source_version_key="v1", input_note="等待填报")
        self.assertEqual(empty.status_code, ConfirmationStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_monthly_finance_input(empty.pk)
        complete = confirm_monthly_finance_input(record_monthly_finance_input(
            **keys, source_version_key="v2", base_cost="0", supersedes_id=empty.pk, correction_reason="已明确基础成本为零",
        ).pk)
        self.assertEqual(complete.base_cost, Decimal(0))
        self.assertIsNone(complete.sales_expense)

    def test_shared_expense_has_no_invented_project_and_can_be_revised(self):
        keys = {
            "expense_key": "rent-1", "period_month": self.business_month, "expense_category_code": "RENT",
            "amount": "30", "source_record_key": "rent-doc", "department_id": self.department.pk,
        }
        shared = confirm_expense_input(record_expense_input(**keys, source_version_key="v1", assignment_code="SHARED").pk)
        self.assertIsNone(shared.project_id)
        self.assertIsNone(shared.allocation_rule_version)
        with self.assertRaises(ValidationError):
            record_expense_input(**keys, source_version_key="v1", assignment_code="DIRECT")
        with self.assertRaises(ValidationError):
            record_expense_input(**keys, source_version_key="v2", assignment_code="SHARED", project_id=self.project.pk)
        direct = confirm_expense_input(record_expense_input(
            **keys, source_version_key="v2", assignment_code="DIRECT", project_id=self.project.pk,
            supersedes_id=shared.pk, correction_reason="凭证核对后明确项目归属",
        ).pk)
        self.assertEqual((direct.project_id, direct.supersedes_id), (self.project.pk, shared.pk))
        self.assertEqual(shared.assignment_code, "SHARED")
