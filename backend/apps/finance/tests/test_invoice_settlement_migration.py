"""以旧发票及其开票反馈复验升级，来源单号相同也须保留原始关系。"""
from datetime import date
from decimal import Decimal

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from apps.finance.invoice_models import Invoice
from apps.org.models import Department
from apps.pm.models import Client, Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback


class InvoiceSettlementMigrationTests(TransactionTestCase):
    def test_legacy_invoice_retains_its_feedback_without_inferring_a_settlement(self):
        previous = ("fin", "0007_invoice_replacement")
        current = ("fin", "0008_invoice_settlement_basis")
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([previous])
            old_invoice = executor.loader.project_state([previous]).apps.get_model("fin", "Invoice")
            month = date(2026, 8, 1)
            instant = timezone.now()
            department = Department.objects.create(name="存量票据部门", code="LEGACY-INV")
            client = Client.objects.create(client_code="LEGACY-C", code_month=month, sequence_no=1,
                name="老客户", create_request_key="legacy-client", create_request_fingerprint="a" * 64)
            project = Project.objects.create(project_code="LEGACY-P", code_month=month, sequence_no=1,
                name="原项目", starts_on=month, client=client, department=department,
                create_request_key="legacy-project", create_request_fingerprint="b" * 64)
            common = dict(project_id=project.pk, business_period_month=month, settlement_period_month=month,
                          occurred_at=instant, source_version_key="1")
            # 老票有自由填写的来源单号，恰好与真实结算单同号，已有开票反馈仍须保留。
            confirm_settlement_feedback(record_settlement_feedback(**common, feedback_key="legacy-set",
                feedback_kind_code="SETTLEMENT", financial_record_key="SET-OLD", source_record_key="SET-OLD",
                recognized_income_amount="75.00", settlement_amount="90.00").pk)
            feedback = confirm_settlement_feedback(record_settlement_feedback(**common, feedback_key="legacy-inv",
                feedback_kind_code="INVOICE", financial_record_key="INV-OLD", source_record_key="INV-OLD",
                invoice_amount="80.00").pk)
            old = old_invoice.objects.create(project_id=project.pk, client_id=client.pk, business_period_month=month,
                settlement_period_month=month, issued_on=month, subject_code="A", issuer_name="原销方", buyer_name="老客户",
                invoice_type="普票", invoice_no="INV-OLD", gross_amount="80.00", source_record_key="SET-OLD",
                status_code="CONFIRMED", confirmed_at=instant, feedback_id=feedback.pk, request_key="legacy-invoice",
                request_fingerprint="c" * 64)
            MigrationExecutor(connection).migrate([current])
            migrated = Invoice.objects.get(pk=old.pk)
            self.assertEqual((migrated.invoice_key, migrated.gross_amount, migrated.confirmed_at, migrated.feedback_id,
                              migrated.source_record_key), (old.invoice_key, Decimal("80.00"), instant, feedback.pk, "SET-OLD"))
            self.assertIsNone(migrated.settlement_feedback_id)
            self.assertIsNone(migrated.suggested_gross_amount)
            self.assertFalse(migrated.initial_adjustment_reason)
        finally:
            MigrationExecutor(connection).migrate(latest)
