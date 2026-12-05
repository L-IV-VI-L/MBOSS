"""核对跨期开票、来源权限和筛选前分页，使用正式项目收入与开票入口。"""
from datetime import date, datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from apps.core.tests.test_authentication import FAST_HASHERS
from apps.finance.invoice_models import Invoice
from apps.finance.manual_expense_models import ManualExpense
from apps.finance.services import invoices, manual_expenses
from apps.finance.tests import test_project_income_workbench as income_tests


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class InvoiceProgressTests(TestCase):
    base = income_tests.ProjectIncomeLedgerTests
    setUp, post, add_version, settlement = base.setUp, base.post, base.add_version, base.settlement
    ledger_page, detail, filter_reader, debt = base.ledger_page, base.detail, base.filter_reader, base.debt
    report, income = base.report, base.income
    month = date(2026, 8, 1)

    def issue(self, number, amount, source=None, *, historic=False):
        data = dict(project_id=self.p.pk, invoice_no=number, gross_amount=amount, subject_code="ISSUER",
            issuer_name="测试主体", invoice_type="电子普票", source_record_key=number,
            business_period_month=self.month, settlement_period_month=self.month, issued_on=date(2026, 8, 18))
        if source is not None:
            data.update(settlement_feedback_id=source.pk, initial_adjustment_reason="双方约定本次票面")
        original = invoices.draft(self.p, data, self.admin, number+"-draft")
        stamp = timezone.make_aware(datetime(2026, 8, 18, 12)) if historic else timezone.now()
        with patch("apps.finance.services.invoices.now", return_value=stamp):
            invoices.apply_command(original, "confirm", {}, self.admin, number+"-sign", original.action_version)
        original.refresh_from_db()
        return original

    def exception(self, original, command, number, amount):
        day = date(2027, 1, 8)
        data = dict(business_period_month=day.replace(day=1), settlement_period_month=day.replace(day=1),
            issued_on=day, invoice_no=number, gross_amount=amount, exception_voucher=number)
        if command == "replace":
            data["cancellation_on"] = day
        invoices.apply_command(original, command, data, self.admin, number+"-draft", original.action_version)
        row = Invoice.objects.get(invoice_no=number)
        invoices.apply_command(row, "confirm", {}, self.admin, number+"-sign", row.action_version)
        row.refresh_from_db()
        return row

    def amounts(self, status, net, remaining):
        result = self.detail()
        self.assertEqual((result["invoice_status"], result["effective_invoice_amount"], result["remaining_invoice_amount"]),
                         (status, net, remaining))
        return result

    def test_partial_full_credit_reissue_replace_and_independent_keep_months(self):
        source = self.settlement(settled_at="2026-09-05T10:00:00+08:00")
        first = self.issue("I-ONE", "600.00", source, historic=True)
        self.issue("I-FREE", "200.00")
        before = self.amounts("部分开票", "600.00", "400.00")
        self.assertIsNone(before["recognized_income"])
        self.assertEqual(before["independent_invoice_amount"], "200.00")
        self.assertEqual(self.detail("2026-09")["recognized_income"], "1000.00")
        red = self.exception(first, "credit", "I-RED", "600")
        self.amounts("全冲待重开", "0.00", "1000.00")
        self.exception(red, "reissue", "I-NEW", "600")
        self.amounts("部分开票", "600.00", "400.00")
        last = self.issue("I-REST", "400", source, historic=True)
        self.exception(last, "replace", "I-SWAP", "400")
        result = self.amounts("补开完成", "1000.00", "0.00")
        proof = [r for s in result["sections"] for r in s["rows"] if r.get("source_resource")=="finance.invoice"]
        self.assertEqual(next(r for r in proof if r["document_no"]=="I-RED")["effective_invoice_amount"], "-600.00")
        self.assertEqual(next(r for r in proof if r["document_no"]=="I-SWAP")["effective_invoice_amount"], "0.00")
        self.assertEqual(self.detail("2027-01")["invoice_status"], "无已确认结算")

    def test_latest_confirmed_revision_and_remaining_per_settlement(self):
        a, b = self.settlement("A"), self.settlement("B")
        invoice = self.issue("I-OVER", "1100", a)
        self.amounts("待核对", "1100.00", "1000.00")
        invoices.apply_command(invoice, "revise", dict(gross_amount="800", correction_reason="按最终确认票额"),
                               self.admin, "rev-draft", invoice.action_version)
        self.amounts("待核对", "1100.00", "1000.00")
        revision = Invoice.objects.get(supersedes=invoice)
        invoices.apply_command(revision, "confirm", {}, self.admin, "rev-sign", revision.action_version)
        self.amounts("部分开票", "800.00", "1200.00")
        choices = self.client.get("/api/finance/invoices/settlement-options/",dict(
            period_month="2026-08",project_id=self.p.pk)).json()["results"]
        self.assertEqual({r["id"]: r["remaining_invoice_amount"] for r in choices}, {a.pk:"200.00", b.pk:"1000.00"})

    def test_combined_statuses_filter_before_count_pagination_and_by_permissions(self):
        a = self.settlement()
        self.issue("I-PART", "400", a)
        self.debt("AR-PART", a)
        match = dict(project_name=self.p.name, department_id=self.department.pk, income_status="confirmed",
                     invoice_status="partial", payment_status="unpaid", end_month="2026-09", page_size=1)
        data = self.ledger_page(**match)
        self.assertEqual((data["count"], data["results"][0]["id"]), (1,self.p.pk))
        self.assertEqual(self.ledger_page(**{**match, "payment_status":"paid"})["count"], 0)
        query = dict(invoice_status="none", end_month="2026-09", page_size=1)
        pages = [self.ledger_page(page=n, **query) for n in (1,2,3)]
        self.assertTrue(all(page["count"] == 3 for page in pages))
        self.assertEqual(len({(p["results"][0]["id"],p["results"][0]["period_month"]) for p in pages}), 3)
        self.assertEqual(self.client.get(self.report,{"invoice_status":"UNKNOWN"}).status_code,400)
        self.filter_reader("report_limited", {"invoice_status","income_status","payment_status","project_code"}, {"project_code"})
        self.assertEqual(self.ledger_page()["status_filters"], {})
        self.assertNotIn("invoice_status", self.detail())
        for field,value in (("invoice_status","partial"),("income_status","confirmed"),("payment_status","unpaid")):
            self.assertEqual(self.client.get(self.report,{"period_month":"2026-08",field:value}).status_code,403)

    def test_advertising_effective_original_and_receipt_permissions(self):
        doc = ManualExpense.objects.create(entity_name="测试", voucher_no="AD-48", voucher_line=1, period_month=self.month,
            expense_subject="DOUYIN_ADS", amount="48", bearer_code="PROJECT", project=self.p, department=self.department,
            created_by=self.admin, source_reference="原始费用")
        manual_expenses.confirm(doc,self.admin)
        def basis():
            return self.client.get(f"{self.report}{self.p.pk}/invoice-basis/",{"period_month":"2026-08"}).json()
        result = basis()
        self.assertEqual(result["amounts_and_status"]["ad_spend_amount"], "48.00")
        self.assertEqual([x["source_id"] for x in result["sources"] if x.get("source_resource")=="finance.manual_expense"],[doc.pk])
        version = ManualExpense.objects.create(entity_name=doc.entity_name, voucher_no=doc.voucher_no, voucher_line=1,
            period_month=self.month, expense_subject="SALES_OTHER", amount="50", bearer_code="PROJECT", project=self.p,
            department=self.department, created_by=self.admin, source_reference="新凭据", revision_no=2,
            supersedes=doc, correction_reason="更正费用科目")
        self.assertEqual(basis()["amounts_and_status"]["ad_spend_amount"],"48.00")
        manual_expenses.confirm(version,self.admin)
        self.assertEqual(basis()["amounts_and_status"]["ad_spend_amount"],"0.00")
        self.filter_reader("report_no_receipt",{"ad_spend_amount","evidence"},{"name"})
        self.assertNotIn("ad_spend_amount",basis()["amounts_and_status"])
