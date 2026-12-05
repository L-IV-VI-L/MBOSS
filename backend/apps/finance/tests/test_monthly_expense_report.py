"""按真实终审付款和手录记录验证跨月去重、归类、可见金额及明细翻页。"""
from datetime import date

from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.expense_mapping_declaration import RESOURCE as MAPPING
from apps.finance.manual_expense_declaration import FIELDS, RESOURCE as MANUAL
from apps.finance.models import ManualExpense, ReimbursementPaymentLine
from apps.finance.services.manual_expenses import confirm
from apps.finance.services.monthly_expense_report import REPORT
from apps.finance.tests import test_reimbursement_payments, test_workbench
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MonthlyExpenseReportTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    prepare = test_reimbursement_payments.ReimbursementPaymentTests.prepare
    do = test_reimbursement_payments.ReimbursementPaymentTests.do
    url_report = "/api/finance/operating-expenses/"

    def original(self,voucher,amount,*,entity="合成公司",code="HANDLING_FEE",period=date(2026,9,1)):
        row = ManualExpense.objects.create(entity_name=entity,voucher_no=voucher,voucher_line=1,expense_subject=code,
            period_month=period,bearer_code="COMPANY",amount=amount,source_reference="核对银行凭据",created_by=self.admin)
        confirm(row,self.admin)
        return row

    def report(self, **query):
        return self.client.get(self.url_report,{"period_month":"2026-09",**query})

    def test_group_totals_paginate_and_normalized_cross_month_overlap(self):
        path = self.prepare()
        self.do(path,"pay_line","paid",test_reimbursement_payments.ReimbursementPaymentTests.pay(1,"100.00","BANK-100","2026-09-06"))
        self.original("fee-1","15.30")
        second = self.original("fee-2","10.00")
        unknown = self.original("other","88.00",code="OTHER")
        self.original("amount-zero","0.00",entity="独立公司")
        report = self.report(entity=" 合成公司 ",page_size=1).json()
        self.assertEqual((report["count"],len(report["results"]),report["summary"]["known_total"]),(4,1,"125.30"))
        self.assertEqual({r["code"]:r["amount"] for r in report["summary"]["items"]},{"HANDLING_FEE":"25.30","TRAVEL":"100.00"})
        fees = self.report(entity="合成公司",item="HANDLING_FEE",page_size=1,page=2).json()
        self.assertEqual((fees["count"],fees["summary"],fees["results"][0]["original_id"]),(2,report["summary"],second.pk))
        pending, = self.report(entity="合成公司",status="pending").json()["results"]
        self.assertEqual((pending["source_id"],pending["used_amount"],pending["original_amount"]),(unknown.pk,None,"88.00"))
        self.assertIn("原科目待归类",pending["issues"])
        zero = self.report(entity="独立公司").json()["summary"]
        self.assertEqual((zero["known_total"],zero["confirmed_count"]),("0.00",1))
        self.assertIsNone(self.report(entity="其他主体").json()["summary"]["known_total"])
        self.original(" ｂａｎｋ-１００ ","100",period=date(2026,10,1))
        held = self.report(entity="合成公司",status="pending").json()
        self.assertEqual((held["count"],held["summary"]["known_total"]),(2,"25.30"))
        row, = self.report(entity="合成公司",period_month="2026-10").json()["results"]
        self.assertEqual((row["used_amount"],row["issues"]),(None,["手录与报销有相同的凭据号，待核对"]))
        for params in ({"item":"invalid"},{"status":"X"},{"period_month":"2026-13"},{"page_size":101}):
            self.assertEqual(self.report(**params).status_code,400)

    def test_source_scope_amount_and_report_permissions(self):
        self.original("visible-only-with-amount","35.00")
        def read_as(username,fields=None,*,include_report=True):
            rights={MANUAL:"view","finance.reimbursement":"view",MAPPING:"view"}
            if include_report:
                rights[REPORT]="view"
            actor = create_operator(admin=self.admin,catalog=get_catalog(),username=username,password=PASSWORD,
                department=self.department,department_ids=(self.department.pk,),rights=rights,menus=set(rights),
                company_resources=(MANUAL,),read_fields=fields or {})
            sign_in(self.client,actor.username,PASSWORD)
        read_as("monthly-no-report",include_report=False)
        self.assertEqual(self.report().status_code,403)
        read_as("monthly-no-amount",{MANUAL:set(FIELDS)-{"amount"}})
        result = self.report().json()
        self.assertEqual((result["count"],result["summary"]["known_total"]),(0,None))
        read_as("monthly-no-detail",{REPORT:{"id","period_month","entity","summary"}})
        self.assertEqual(self.report().status_code,403)
        read_as("monthly-reader")
        result = self.report().json()
        self.assertEqual(result["summary"]["known_total"],"35.00")

    def test_shared_payment_needs_access_to_every_project(self):
        path = self.prepare()
        data = test_reimbursement_payments.ReimbursementPaymentTests.pay(2,"50.00","BANK-SHARED","2026-09-06")
        self.do(path,"pay_line","shared",data)
        cash = ReimbursementPaymentLine.objects.get()
        for project,amount in zip(self.projects,("20.00","30.00")):
            self.do(path,"share_payment","part-"+amount,{"payment_line_id":cash.pk,"project_id":project.pk,
                    "share_amount":amount,"correction_reason":"按两个部门的项目份额确认"})
        self.assertEqual(self.report().json()["summary"]["known_total"],"50.00")
        rights = {code:"view" for code in (REPORT,MANUAL,MAPPING,"finance.reimbursement")}
        actor = create_operator(admin=self.admin,catalog=get_catalog(),username="report-one-dept",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights=rights,menus=set(rights))
        sign_in(self.client,actor.username,PASSWORD)
        report = self.report().json()
        self.assertEqual((report["count"],report["summary"]["known_total"]),(0,None))
