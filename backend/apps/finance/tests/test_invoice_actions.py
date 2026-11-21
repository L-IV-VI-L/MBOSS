"""通过同源 Session 验证开票、项目版本反馈、私有原件和旧版打印。"""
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
