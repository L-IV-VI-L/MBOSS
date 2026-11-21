"""通过同源 Session 验证开票、项目版本反馈、私有原件和旧版打印。"""
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.finance.invoice_models import Invoice
from apps.finance.tests import test_workbench
from apps.infra.models import AuditLog
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class InvoiceActionsTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    invoices = "/api/finance/invoices/"

    def create(self, key, project=0, **changes):
        body = dict(request_key=key, project_id=self.projects[project].pk, issued_on="2026-08-20",
                    business_period_month="2026-08-01", settlement_period_month="2026-09-01",
                    subject_code="SELLER", issuer_name="演练公司", invoice_type="电子普票",
                    invoice_no="INV-00041", gross_amount="106.00", net_amount="100", tax_amount="6",
                    source_record_key="原单-"+key)
        return submit(self.client, self.invoices, {**body, **changes})

    def action(self, row, cmd, key, **fields):
        row.refresh_from_db()
        return submit(self.client, f"{self.invoices}{row.pk}/{cmd}/",
                      {"request_key":key, "action_version":row.action_version, **fields})

    def attach(self, url, data):
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return self.client.generic("POST",url,data,content_type="application/octet-stream",
                                   HTTP_X_CSRFTOKEN=token, HTTP_X_FILE_NAME="original.pdf")

    def test_version_original_and_feedback(self):
        self.assertEqual(self.create("new").status_code,204)
        self.assertEqual(self.create("new").status_code,204)
        row=Invoice.objects.get()
        url=f"{self.invoices}{row.pk}/original/"
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.action(row,"update","edit",issued_on="2026-08-21").status_code,204)
        self.assertEqual(self.action(row,"confirm","sign").status_code,204)
        content=b"%PDF-1.4\n% exercise original\n%%EOF"
        self.assertEqual(self.attach(url,content).status_code,204)
        self.assertEqual(self.attach(url,content).status_code,204)
        self.assertEqual(self.attach(url,content+b"x").status_code,400)
        result=self.client.get(url)
        self.assertEqual((result.status_code,result.content,result["Content-Type"]),(200,content,"application/pdf"))
        self.assertIn("no-store",result["Cache-Control"])
        self.assertIn("print_original",self.client.get(f"{self.invoices}{row.pk}/").json()["actions"])
        self.assertEqual(self.action(row,"revise","amend",gross_amount="212",net_amount="200",tax_amount="12",
                                     correction_reason="原单价税金额抄录有误").status_code,204)
        second=Invoice.objects.get(revision_no=2)
        self.assertEqual(self.action(second,"confirm","sign-2").status_code,204)
        feedback=SettlementFeedback.objects.get(revision_no=2)
        row.refresh_from_db()
        self.assertEqual(feedback.supersedes_id,row.feedback_id)
        self.assertEqual(self.client.get(url).content,content)
        self.assertEqual(self.client.get(f"{self.invoices}{second.pk}/original/").status_code,403)

    def test_conflicting_source_invalid_amount_and_stale_edits(self):
        self.assertEqual(self.create("invalid",gross_amount="100").status_code,400)
        self.assertEqual(self.create("good").status_code,204)
        row=Invoice.objects.get()
        self.assertEqual(self.action(row,"confirm","sign").status_code,204)
        self.assertEqual(self.create("duplicate",1).status_code,204)
        other=Invoice.objects.get(request_key="duplicate")
        self.assertEqual(self.action(other,"confirm","bad-confirm").status_code,400)
        self.assertEqual(SettlementFeedback.objects.count(),1)
        response=self.action(other,"update","stale",action_version=0,invoice_no="X")
        self.assertEqual(response.status_code,400)
        self.assertEqual(self.action(other,"void","discard").status_code,204)
        self.assertEqual(self.action(other,"confirm","after-void").status_code,400)

    def test_beijing_cutoff_and_stale_correction_draft(self):
        """确认时刻用 UTC 输入；末日最后一微秒可办，旧版和新版共用首次确认日。"""
        self.assertEqual(self.create("deadline").status_code, 204)
        root = Invoice.objects.get()
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-07-31T16:01:00+00:00")):
            self.assertEqual(self.action(root, "confirm", "confirm-root").status_code, 204)
        deadline = "2026-08-31"
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-08-31T15:59:59.999999+00:00")):
            self.assertEqual(self.action(root, "revise", "within", correction_reason="实票日期复核").status_code, 204)
            second = Invoice.objects.get(revision_no=2)
            self.assertEqual(self.action(second, "confirm", "confirm-within").status_code, 204)
            detail = self.client.get(f"{self.invoices}{second.pk}/").json()
            self.assertEqual(detail["correction_deadline"], deadline)
            self.assertIn("revise", detail["actions"])
            self.assertEqual(self.action(second, "revise", "pending", correction_reason="待核").status_code, 204)
            third = Invoice.objects.get(revision_no=3)
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-08-31T16:00:00+00:00")):
            self.assertEqual(self.action(third, "update", "late-edit", issuer_name="迟到更正").status_code, 400)
            self.assertEqual(self.action(third, "confirm", "late-confirm").status_code, 400)
            self.assertEqual(self.client.get(f"{self.invoices}{third.pk}/").json()["actions"], ["void"])
            self.assertEqual(self.action(third, "void", "discard-late").status_code, 204)
            self.assertEqual(self.action(second, "revise", "late-revise", correction_reason="超期").status_code, 400)
            detail = self.client.get(f"{self.invoices}{second.pk}/").json()
            self.assertNotIn("revise", detail["actions"])
            self.assertIn("credit", detail["actions"])
            self.assertEqual(SettlementFeedback.objects.count(), 2)

    def test_late_actual_credit_and_reissue_preserve_original_and_signed_feedback(self):
        """原件和正票不变，部分冲红检查余额，重开使用独立实际票号和凭据。"""
        self.assertEqual(self.create("except-root").status_code, 204)
        root = Invoice.objects.get()
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-08-20T02:00:00+00:00")):
            self.assertEqual(self.action(root, "confirm", "root-sign").status_code, 204)
        content = b"%PDF-1.4\n% historical invoice\n%%EOF"
        url = f"{self.invoices}{root.pk}/original/"
        self.assertEqual(self.attach(url, content).status_code, 204)
        fields = dict(issued_on="2026-09-25", business_period_month="2026-09-01", settlement_period_month="2026-09-01",
                      invoice_no="RED-24", gross_amount="80.00", exception_voucher="财务红票凭据24")
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-09-25T04:00:00+00:00")):
            self.assertEqual(self.action(root, "credit", "missing-proof", **{**fields, "exception_voucher":" "}).status_code, 400)
            self.assertEqual(self.action(root, "credit", "red-1", **fields).status_code, 204)
            red = Invoice.objects.get(request_key="red-1")
            self.assertEqual(self.action(red, "confirm", "red-confirm").status_code, 204)
            self.assertEqual(self.action(root, "replace", "blocked-after-partial", **{**fields, "cancellation_on":"2026-09-25","gross_amount":"106"}).status_code, 400)
            self.assertEqual(self.action(root, "credit", "over-red", **{**fields, "invoice_no":"RED-25", "gross_amount":"26.01"}).status_code, 400)
            self.assertEqual(self.action(red, "reissue", "over-reissue", **{**fields, "invoice_no":"BAD-25","gross_amount":"80.01"}).status_code, 400)
            self.assertEqual(self.action(red, "reissue", "new-paper", **{**fields, "invoice_no":"NEW-25", "exception_voucher":"重开凭据25"}).status_code, 204)
            replacement = Invoice.objects.get(request_key="new-paper")
            self.assertEqual(self.action(replacement, "update", "inflate", gross_amount="80.01").status_code, 400)
            self.assertEqual(self.action(replacement, "confirm", "new-sign").status_code, 204)
            self.assertEqual(self.action(red, "reissue", "twice", **fields).status_code, 400)
        self.assertEqual((red.exception_origin_id, replacement.exception_origin_id), (root.pk, red.pk))
        self.assertEqual(self.client.get(url).content, content)
        facts = list(SettlementFeedback.objects.order_by("pk").values_list("invoice_amount", "related_financial_record_key"))
        self.assertEqual(facts, [(Decimal("106"), None), (Decimal("-80"), "INV-00041"), (Decimal("80"), "RED-24")])
        # 普通账号没有新动作授权，直接构造另办请求也不允许写入。
        staff = User.objects.create_user("invoice_plain", PASSWORD, department=self.department, must_change_password=False)
        restricted = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(restricted, staff.username).status_code, 200)
        self.assertEqual(submit(restricted, f"{self.invoices}{root.pk}/credit/", {**fields,"request_key":"denied","action_version":1}).status_code, 403)

    def test_full_replacement_posts_original_cancellation_once_on_effective_date(self):
        self.assertEqual(self.create("original").status_code, 204)
        origin = Invoice.objects.get()
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-08-21T00:00:00+08:00")):
            self.assertEqual(self.action(origin, "confirm", "confirm-origin").status_code, 204)
        origin.refresh_from_db()
        original_confirmation = origin.confirmed_at
        old_pdf = b"%PDF-1.4\n% original\n%%EOF"
        new_pdf = b"%PDF-1.4\n% replacement\n%%EOF"
        source_url = f"{self.invoices}{origin.pk}/original/"
        self.assertEqual(self.attach(source_url, old_pdf).status_code, 204)
        fields = dict(issued_on="2026-10-01", invoice_no="ACTUAL-REPLACEMENT", business_period_month="2026-10-01",
                      settlement_period_month="2026-10-01", gross_amount="106", net_amount="104", tax_amount="2",
                      exception_voucher="VOID-PROOF-09", cancellation_on="2026-09-30")
        with patch("apps.finance.services.invoices.now", return_value=datetime.fromisoformat("2026-10-01T12:00:00+08:00")):
            self.assertIn("replace", self.client.get(f"{self.invoices}{origin.pk}/").json()["actions"])
            missing_date = {k:v for k, v in fields.items() if k != "cancellation_on"}
            self.assertEqual(self.action(origin, "replace", "no-date", **missing_date).status_code, 400)
            self.assertEqual(self.action(origin, "replace", "no-proof", **{**fields,"exception_voucher":" "}).status_code, 400)
            self.assertEqual(self.action(origin, "replace", "partial", **{**fields,"gross_amount":"100","net_amount":"98"}).status_code, 400)
            self.assertEqual(self.action(origin, "replace", "replace", **fields).status_code, 204)
            self.assertEqual(self.action(origin, "replace", "second", **fields).status_code, 400)
            self.assertEqual(self.action(origin, "credit", "also-credit", **missing_date).status_code, 400)
            replacement = Invoice.objects.get(request_key="replace")
            self.assertEqual(SettlementFeedback.objects.count(), 1)
            request = {"request_key":"confirm-new", "action_version":replacement.action_version}
            for _ in range(2):
                self.assertEqual(submit(self.client, f"{self.invoices}{replacement.pk}/confirm/", request).status_code, 204)
            replacement.refresh_from_db()
            self.assertEqual(self.action(replacement, "revise", "revise-new", correction_reason="复核票面名称").status_code, 204)
            revised = Invoice.objects.get(request_key="revise-new")
            self.assertEqual(self.action(revised, "confirm", "confirm-revised").status_code, 204)
            self.assertEqual(revised.cancellation_feedback_id, replacement.cancellation_feedback_id)
        self.assertEqual(self.attach(f"{self.invoices}{replacement.pk}/original/", new_pdf).status_code, 204)
        self.assertEqual(self.client.get(source_url).content, old_pdf)
        self.assertEqual(self.client.get(f"{self.invoices}{replacement.pk}/original/").content, new_pdf)
        cancellation = SettlementFeedback.objects.get(source_system_code="MBOSS_INVOICE_CANCEL")
        self.assertEqual(cancellation.pk, replacement.cancellation_feedback_id)
        self.assertEqual((cancellation.invoice_amount, cancellation.tax_amount, cancellation.recognized_income_amount),
                         (Decimal("-106"), Decimal("-6"), None))
        self.assertEqual((cancellation.business_period_month.isoformat(), cancellation.settlement_period_month.isoformat(),
                          cancellation.occurred_at.isoformat(), cancellation.related_financial_record_key),
                         ("2026-09-01", "2026-09-01", "2026-09-29T16:00:00+00:00", origin.invoice_no))
        self.assertEqual((replacement.feedback.invoice_amount, replacement.feedback.tax_amount, replacement.feedback.recognized_income_amount),
                         (Decimal("106"), Decimal("2"), None))
        origin.refresh_from_db()
        self.assertEqual(origin.confirmed_at, original_confirmation)
        self.assertNotIn("replace", self.client.get(f"{self.invoices}{origin.pk}/").json()["actions"])
        for month, amount in (("2026-08", "106.00"), ("2026-09", "-106.00"), ("2026-10", "106.00")):
            report = self.client.get(f"/api/finance/reconciliation/{origin.project_id}/", {"period_month": month})
            self.assertEqual(report.status_code, 200)
            self.assertEqual((report.json()["month_invoiced"], report.json()["month_income"]), (amount, "0.00"))

    def test_staff_original_requires_matching_view_and_download_grants_after_revocation(self):
        rows = []
        contents = [b"%PDF-1.4\n% department one\n%%EOF", b"%PDF-1.4\n% department two\n%%EOF"]
        for index, content in enumerate(contents):
            key = f"scope-{index}"
            self.assertEqual(self.create(key, index, invoice_no=f"INV-SCOPE-{index}").status_code, 204)
            invoice = Invoice.objects.get(request_key=key)
            self.assertEqual(self.action(invoice, "confirm", f"confirm-{key}").status_code, 204)
            self.assertEqual(self.attach(f"{self.invoices}{invoice.pk}/original/", content).status_code, 204)
            rows.append(invoice)
        own, other = [f"{self.invoices}{row.pk}/" for row in rows]
        staff = User.objects.create_user("invoice_staff", PASSWORD, department=self.department, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.admin, catalog=catalog, code="invoice_staff", name="部门票据查阅", protected=False)
        assign_role(actor=self.admin, catalog=catalog, role_id=role.pk, user_id=staff.pk)
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client, staff.username).status_code, 200)
        original = FieldRule("finance.invoice.field.original_file", "PLAIN")
        status = FieldRule("finance.invoice.field.status_code", "PLAIN")

        def grants(*rules):
            replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=rules)

        def denied(detail_url):
            result = client.get(detail_url + "original/")
            self.assertEqual(result.status_code, 403)
            for content in contents:
                self.assertNotIn(content, result.content)

        local_view = GrantRule("finance.invoice.action.view", "DEPT", fields=(status, original))
        local_download = GrantRule("finance.invoice.action.download", "DEPT", fields=(original,))
        grants(local_view, local_download)
        self.assertEqual([r["id"] for r in client.get(self.invoices).json()["results"]], [rows[0].pk])
        self.assertIn("print_original", client.get(own).json()["actions"])
        result = client.get(own + "original/")
        self.assertEqual((result.status_code, result.content), (200, contents[0]))
        self.assertNotIn("original.pdf", result["Content-Disposition"])
        self.assertEqual(client.get(other).status_code, 403)
        denied(other)

        grants(GrantRule("finance.invoice.action.view", "ALL", fields=(status, original)), local_download)
        self.assertNotIn("print_original", client.get(other).json()["actions"])
        denied(other)
        grants(GrantRule("finance.invoice.action.view", "DEPT", fields=(status,)), local_download)
        self.assertNotIn("print_original", client.get(own).json()["actions"])
        denied(own)
        grants(local_view, GrantRule("finance.invoice.action.download", "DEPT"))
        self.assertNotIn("print_original", client.get(own).json()["actions"])
        denied(own)
        grants(local_view)
        self.assertNotIn("print_original", client.get(own).json()["actions"])
        denied(own)
        self.assertEqual(list(AuditLog.objects.filter(actor=staff, resource_code="finance.invoice",
                                                    action="policy.read").values_list("target_id", "detail")),
                         [(str(rows[0].pk), {"operation": "download"})])
