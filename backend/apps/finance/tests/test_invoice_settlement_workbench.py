"""从正式财务入口核对开票建议、首次差异、业务月收入及原单字段授权。"""
from datetime import date
from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.invoice_models import Invoice
from apps.finance.services.maintenance import version
from apps.finance.tests import test_workbench
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class InvoiceSettlementWorkbenchTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    invoices = "/api/finance/invoices/"
    income = "/api/finance/income/"

    def post(self, url, data, status=204):
        response = submit(self.client, url, data)
        self.assertEqual(response.status_code, status, response.content)

    def settlement(self, key="SET-8", **changes):
        data = {"project_id":self.projects[0].pk, "settlement_no":key, "request_key":key,
                "business_period_month":"2026-08-01", "settlement_period_month":"2026-09-01",
                "settled_at":"2026-09-02T10:00:00+08:00", "recognized_income_amount":"950",
                "settlement_amount":"1100.00", "source_reference":"双方结算原单", **changes}
        self.post(self.income, data)
        row = SettlementFeedback.objects.get(financial_record_key=key)
        self.post(f"{self.income}{row.pk}/confirm/", {"request_key":"sign-"+key, "action_version":version(row)})
        return row

    def options(self, project=None, **query):
        return self.client.get(self.invoices+"settlement-options/", {
            "period_month":"2026-08", "project_id":(project or self.projects[0]).pk, **query})

    def invoice_values(self, source):
        return {"project_id":self.projects[0].pk, "business_period_month":"2026-08-01",
                "settlement_period_month":"2026-09-01", "issued_on":"2026-09-18", "subject_code":"SELLER",
                "issuer_name":"经办公司", "invoice_type":"电子普票", "invoice_no":"INV-8", "gross_amount":"1000",
                "source_record_key":"原票申请单", "settlement_feedback_id":source.pk, "request_key":"first-invoice"}

    def test_start_adjust_confirm_and_reconcile_two_months(self):
        source = self.settlement()
        start = self.client.get(f"{self.income}{source.pk}/").json()
        self.assertIn("start_invoice",start["actions"])
        choice, = self.options(settlement_feedback_id=source.pk).json()["results"]
        self.assertEqual((choice["id"], choice["settlement_no"], choice["suggested_gross_amount"]),
                         (source.pk, "SET-8", "1100.00"))
        values = self.invoice_values(source)
        self.post(self.invoices, values, 400)
        self.post(self.invoices, {**values,"initial_adjustment_reason":"本次分期开票","suggested_gross_amount":"1000"}, 403)
        values["initial_adjustment_reason"] = "本次分期开票"
        self.post(self.invoices, values)
        self.post(self.invoices, values)
        row = Invoice.objects.get()
        detail = self.invoices+str(row.pk)+"/"
        saved = self.client.get(detail).json()
        self.assertEqual((saved["settlement_feedback_id"],saved["settlement_no"],saved["settlement_revision_no"],
                          saved["suggested_gross_amount"],saved["initial_adjustment_reason"]),
                         (source.pk,"SET-8",1,"1100.00","本次分期开票"))
        self.assertIn("confirm",saved["actions"])
        confirm = {"request_key":"confirm-8","action_version":saved["action_version"]}
        self.post(detail+"confirm/",confirm)
        self.post(detail+"confirm/",confirm)
        report = f"/api/finance/reconciliation/{self.projects[0].pk}/"
        august = self.client.get(report, {"period_month":"2026-08"}).json()
        september = self.client.get(report, {"period_month":"2026-09"}).json()
        self.assertEqual((august["month_income"], august["month_invoiced"]), ("0.00","0.00"))
        self.assertEqual((september["month_income"], september["month_invoiced"]), ("1100.00","1000.00"))
        self.assertEqual(SettlementFeedback.objects.filter(feedback_kind_code="INVOICE").count(),1)

    def test_current_same_project_month_required_and_conflicting_sources_omitted(self):
        source = self.settlement()
        missing = self.settlement("EMPTY", settlement_amount=None)
        self.assertEqual([row["id"] for row in self.options().json()["results"]],[source.pk])
        self.assertEqual(self.options(self.projects[1]).json()["count"],0)
        self.assertEqual(self.options(period_month="2026-09").json()["count"],0)
        self.post(self.invoices,{**self.invoice_values(missing),"gross_amount":"950"},400)
        self.post(self.invoices,{**self.invoice_values(source),"project_id":self.projects[1].pk},403)
        duplicate = record_settlement_feedback(project_id=self.projects[0].pk,feedback_key="OLD-CHAIN",
            business_period_month=date(2026,8,1),settlement_period_month=date(2026,9,1),feedback_kind_code="SETTLEMENT",
            financial_record_key="set-8",occurred_at=source.occurred_at,source_record_key="old-settlement",
            source_version_key="1",recognized_income_amount="950",settlement_amount="1100")
        confirm_settlement_feedback(duplicate.pk)
        self.assertEqual(self.options().json()["results"],[])
        detail = self.client.get(f"{self.income}{source.pk}/").json()
        self.assertNotIn("start_invoice",detail.get("actions",[]))
        self.post(self.invoices,{**self.invoice_values(source),"gross_amount":"1100"},400)

    def test_denied_settlement_amount_hides_offer_and_frozen_amount_after_access_change(self):
        source = self.settlement()
        values = {**self.invoice_values(source),"initial_adjustment_reason":"按合同分期开首票"}
        self.post(self.invoices,values)
        row = Invoice.objects.get()
        user = create_operator(admin=self.admin,catalog=get_catalog(),username="invoice_limited",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),menus={"finance.invoice","finance.income"},
            rights={"finance.invoice":"view create confirm update","finance.income":"view"},
            read_fields={"finance.income":{"project_id","settlement_no","business_period_month","revision_no","status_code"}})
        sign_in(self.client,user.username)
        self.assertEqual(self.options().status_code,403)
        from_source = self.client.get(f"{self.income}{source.pk}/").json()
        self.assertNotIn("start_invoice",from_source["actions"])
        detail = self.client.get(f"{self.invoices}{row.pk}/").json()
        self.assertEqual(detail["settlement_no"],"SET-8")
        self.assertFalse({"suggested_gross_amount","initial_adjustment_reason"} & detail.keys())
        self.assertFalse({"confirm","update"} & set(detail["actions"]))
        self.post(self.invoices,values,403)
        self.post(f"{self.invoices}{row.pk}/confirm/",{"request_key":"hidden","action_version":row.action_version},403)
        # 源单全额可读、但发票侧未授权参考金额的账号仍可在原有手工开票路径工作。
        manual = create_operator(admin=self.admin,catalog=get_catalog(),username="invoice_manual",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),menus={"finance.invoice","finance.income"},
            rights={"finance.invoice":"view create","finance.income":"view"},
            read_fields={"finance.invoice":{"project_id","settlement_feedback_id","settlement_no","gross_amount"}})
        sign_in(self.client,manual.username)
        self.assertFalse(self.client.get(self.invoices).json()["capabilities"]["can_view_project_basis"])
        self.assertEqual(self.client.get(f"/api/finance/project-income/{self.projects[0].pk}/invoice-basis/",
                                         {"period_month":"2026-08"}).status_code,403)
        self.assertEqual(self.options().status_code,403)
        self.assertEqual(self.options(self.projects[1]).status_code,403)
        self.assertNotIn("start_invoice",self.client.get(f"{self.income}{source.pk}/").json()["actions"])
        self.post(self.invoices,values,403)
        direct = {key:value for key,value in values.items() if key not in ("settlement_feedback_id","initial_adjustment_reason")}
        self.post(self.invoices,{**direct,"request_key":"manual", "invoice_no":"manual"})
        # 票据关联本身即能透露结算所在月份；不可读原单业务月时须一并裁剪。
        hidden_month = create_operator(admin=self.admin,catalog=get_catalog(),username="invoice_hidden_month",
            password=PASSWORD,department=self.department,department_ids=(self.department.pk,),
            rights={"finance.invoice":"view","finance.income":"view"},menus={"finance.invoice"},
            read_fields={"finance.income":{"settlement_amount","status_code","settlement_no","project_id","revision_no"}})
        sign_in(self.client,hidden_month.username)
        protected = self.client.get(f"{self.invoices}{row.pk}/").json()
        self.assertEqual(protected["gross_amount"],"1000.00")
        self.assertFalse({"settlement_feedback_id","settlement_no","settlement_revision_no",
                          "suggested_gross_amount","initial_adjustment_reason"} & protected.keys())
