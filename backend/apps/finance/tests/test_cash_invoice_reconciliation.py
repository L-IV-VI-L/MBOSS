"""同项目两笔结算分别对账，跨月补票、红冲、退款及无关联原单保留各自归属。"""

from datetime import date, datetime
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.utils import timezone
from apps.core.tests.test_authentication import FAST_HASHERS
from apps.finance.services import invoices, receivables
from apps.finance.tests import test_project_income_workbench as ledger
from apps.finance.tests.test_receivables import ReceivableFixtures


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CashInvoiceTests(TestCase):
    setUp = ledger.ProjectIncomeLedgerTests.setUp
    post = ledger.ProjectIncomeLedgerTests.post
    add_version = ledger.ProjectIncomeLedgerTests.add_version
    settlement = ledger.ProjectIncomeLedgerTests.settlement
    debt = ledger.ProjectIncomeLedgerTests.debt
    report, income = ledger.ProjectIncomeLedgerTests.report, ledger.ProjectIncomeLedgerTests.income
    cash = ReceivableFixtures.cash

    def issue(self, source, day, number, value):
        data = {
            "project_id": self.p.pk,
            "invoice_no": number,
            "gross_amount": value,
            "subject_code": "ISSUER",
            "issuer_name": "测试主体",
            "invoice_type": "电子普票",
            "source_record_key": number,
            "business_period_month": day.replace(day=1),
            "settlement_period_month": day.replace(day=1),
            "issued_on": day,
        }
        if source:
            data.update(
                settlement_feedback_id=source.pk,
                business_period_month=source.business_period_month,
                initial_adjustment_reason="按项目约定分次开票",
            )
        row = invoices.draft(self.p, data, self.admin, number + "-draft")
        with patch(
            "apps.finance.services.invoices.now",
            return_value=timezone.make_aware(datetime.combine(day, datetime.min.time())),
        ):
            invoices.apply_command(row, "confirm", {}, self.admin, number + "-sign", row.action_version)
        row.refresh_from_db()
        return row

    def data(self, month):
        response = self.client.get(f"/api/finance/reconciliation/{self.p.pk}/", {"period_month": month})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_cash_matched_to_settlement_only_and_cross_period_supplement(self):
        october = date(2026, 10, 10)
        a = self.settlement("OCT-A", business_period_month="2026-10-01", settlement_amount="100000")
        b = self.settlement("OCT-B", business_period_month="2026-10-01", settlement_amount="80000")
        debt = self.debt("AR-A", a, amount="100000", recognized_on="2026-10-01", due_on="2026-10-31")
        receipt = self.cash(self.p, "BANK", october, "100000")
        receivables.allocate_receivable(
            debt.pk, request_key="MATCH", receipt_id=receipt.pk, effective_on=october, amount="100000"
        )
        self.issue(a, october, "OCT-A1", "60000")
        self.issue(b, october, "OCT-B1", "80000")
        self.issue(None, october, "UNLINKED", "1000")
        self.cash(self.p, "UNMATCHED", october, "7000")
        self.issue(a, date(2026, 11, 9), "NOV-A2", "40000")
        data = self.data("2026-10")
        self.assertEqual(
            (data["month_cash"], data["received_unbilled"], data["closing_balance"]),
            ("107000.00", "40000.00", "0.00"),
        )
        report = data["cash_invoice"]
        self.assertEqual((report["unmatched_cash"], report["independent_invoiced"]), ("7000.00", "1000.00"))
        by_number = {r["settlement_no"]: r for r in report["rows"]}
        self.assertEqual(by_number["OCT-A"]["month_invoiced"], "60000.00")
        self.assertEqual(by_number["OCT-B"]["received_unbilled"], "0.00")
        later = self.data("2026-11")
        self.assertEqual(
            (later["month_cash"], later["month_invoiced"], later["received_unbilled"]), ("0.00", "40000.00", "0.00")
        )

    def test_credit_and_refund_have_separate_effective_dates(self):
        from apps.finance.tests.test_invoice_progress import InvoiceProgressTests

        october = date(2026, 10, 10)
        source = self.settlement("CREDIT-S", business_period_month="2026-10-01", settlement_amount="1000")
        debt = self.debt("CREDIT-AR", source, recognized_on="2026-10-01", due_on="2026-10-31")
        receipt = self.cash(self.p, "CREDIT-BANK", october, "1000")
        allocation = receivables.allocate_receivable(
            debt.pk, request_key="credit-match", receipt_id=receipt.pk, effective_on=october, amount="1000"
        )
        invoice = self.issue(source, october, "CREDIT-TICKET", "1000")
        InvoiceProgressTests.exception(self, invoice, "credit", "RED-ONLY", "200")
        january = self.data("2027-01")
        self.assertEqual(
            (january["month_invoiced"], january["received_unbilled"], january["closing_balance"]),
            ("-200.00", "200.00", "0.00"),
        )
        feb = date(2027, 2, 3)
        refund = self.cash(self.p, "CREDIT-REFUND", feb, "-200", related=receipt.financial_record_key)
        unresolved = self.data("2027-02")
        self.assertIsNone(unresolved["received_unbilled"])
        self.assertEqual(
            (unresolved["cash_invoice"]["unmatched_cash"], unresolved["cash_invoice"]["cash_to_review"]),
            ("0.00", "200.00"),
        )
        receivables.reverse_receivable(
            debt.pk,
            request_key="refund-match",
            allocation_id=allocation.pk,
            effective_on=feb,
            amount="200",
            refund_id=refund.pk,
        )
        later = self.data("2027-02")
        self.assertEqual(
            (
                later["month_invoiced"],
                later["cash_invoice"]["month_refunds"],
                later["received_unbilled"],
                later["closing_balance"],
            ),
            ("0.00", "200.00", "0.00", "200.00"),
        )
        self.assertEqual(self.data("2026-10")["received_unbilled"], "0.00")

    def test_limited_source_fields_hide_pending_even_for_empty_month(self):
        from apps.core.tests.test_authentication import PASSWORD, sign_in
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.rbac.services.registry import get_catalog

        resources = (
            "finance.reconciliation",
            "finance.invoice",
            "finance.receipt",
            "finance.receivable",
            "finance.income",
        )
        actor = create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username="cash_limited",
            password=PASSWORD,
            department=self.p.department,
            department_ids=(self.p.department_id,),
            rights=dict.fromkeys(resources, "view"),
            menus=("finance.reconciliation",),
            read_fields={"finance.income": ("id", "project_id")},
        )
        sign_in(self.client, actor.username)
        data = self.data("2026-10")
        self.assertNotIn("cash_invoice", data)
        self.assertNotIn("received_unbilled", data)
