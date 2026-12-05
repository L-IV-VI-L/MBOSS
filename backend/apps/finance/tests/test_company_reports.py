"""按模拟经营报表对账，并在来源迟到、跨月和部门授权变化后回查各版。"""
from datetime import date, datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client,TestCase,override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS,PASSWORD,sign_in,submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.company_reports import RESOURCE,SOURCE_FIELDS
from apps.finance.expense_mapping_declaration import RESOURCE as MAPPING
from apps.finance.models import CompanyOperatingReport
from apps.finance.services.company_reports import generate_due
from apps.finance.tests.company_month_data import expense,seed_company_month
from apps.org.models import Department
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CompanyReportTests(TestCase):
    month = date(2024,5,1)
    url = "/api/finance/company-reports/"

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("company_report_admin",PASSWORD,must_change_password=False)
        call_command("publish_workbench",apply=True,enable=True,verbosity=0)
        cls.env = seed_company_month(cls.admin,get_catalog(),month=cls.month)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client,self.env["MBOSS_E2E_REPORT_USER"],self.env["MBOSS_E2E_REPORT_PASSWORD"]).status_code,200)

    def get(self,**extra):
        return self.client.get(self.url,{"period_month":"2024-05",**extra})

    def test_sheet_totals_versions_and_source_permissions(self):
        data = self.get().json()
        self.assertTrue(data["can_generate"])
        self.assertIsNone(data["report"])
        request = {"period_month":"2024-05","expected_revision":0,"reason":"核对全公司经营凭据"}
        first = submit(self.client,self.url,request)
        self.assertEqual((first.status_code,first.json()),(200,{"created":True,"revision":1}))
        self.assertEqual(submit(self.client,self.url,request).json(),{"created":False,"revision":1})
        original = self.get().json()["report"]
        self.assertEqual(original["status"],"READY",original)
        self.assertEqual(original["summary"],{"income":"170000.00","project_cost":"56920.00","company_expense":"1350.00",
            "company_labor":"0.00","known_cost":"58270.00","non_operating":"150.00","profit_before_non_operating":"111880.00",
            "profit_after_non_operating":"111730.00","final_profit":"111730.00","labor_percent":"12.88"})
        self.assertEqual([p["income"] for p in original["projects"]],["100000.00","70000.00"])
        rent, = [r for r in original["expenses"] if r["item"]=="RENT_UTILITIES_RENOVATION"]
        self.assertEqual([(p["amount"],p["adopted_in_close"]) for p in rent["shares"]],[("8000.00",True),("4000.00",True)])
        self.assertEqual(next(r["amount"] for r in original["items"] if r["code"]=="RENT_UTILITIES_RENOVATION"),"12000.00")
        expense(self.admin,"QA-MONTH",self.month,"HANDLING_FEE","20",suffix="LATE")
        self.assertEqual(self.get().json()["report"],original)
        self.assertEqual(submit(self.client,self.url,request).status_code,400)
        self.assertEqual(submit(self.client,self.url,{**request,"expected_revision":1}).json(),{"created":True,"revision":2})
        self.assertEqual(self.get(revision=1).json()["report"],original)
        self.assertEqual(self.get().json()["report"]["summary"]["profit_after_non_operating"],"111710.00")
        self.assertEqual(self.get(revision=7).status_code,400)
        dept = Department.objects.get(code="QA-MONTH")
        rights = {r:"view" for r in (*SOURCE_FIELDS,MAPPING)}
        for name,limited,hidden in (("no-other-source",{"finance.income"},{}),
                ("no-source-amount",set(),{"pm.month_result":set(SOURCE_FIELDS["pm.month_result"])-{"labor_cost"}})):
            actor = create_operator(admin=self.admin,catalog=get_catalog(),username=name,password=PASSWORD,department=dept,
                department_ids=(dept.pk,),rights=rights,menus={RESOURCE},company_resources=set(rights)-limited,read_fields=hidden)
            sign_in(self.client,actor.username,PASSWORD)
            self.assertEqual(self.get(revision=1).status_code,403)

    def test_first_of_month_repeat_restart_and_missing_inputs(self):
        with patch("django.utils.timezone.now",return_value=datetime(2024,6,1,tzinfo=ZoneInfo("Asia/Shanghai"))):
            self.assertEqual(len(generate_due()),1)
            self.assertEqual(generate_due(),[])
        with patch("django.utils.timezone.now",return_value=datetime(2024,8,1,tzinfo=ZoneInfo("Asia/Shanghai"))):
            self.assertEqual(len(generate_due()),2)
        june = CompanyOperatingReport.objects.get(period_month=date(2024,6,1))
        self.assertEqual((june.snapshot["status"],june.snapshot["summary"]["profit_after_non_operating"]),("PENDING",None))
        self.assertEqual(CompanyOperatingReport.objects.count(),3)
        expense(self.admin,"QA-MONTH",self.month,"OTHER","99",suffix="UNMAPPED")
        self.assertEqual(submit(self.client,self.url,{"period_month":"2024-05","expected_revision":1,"reason":"核对待归类项"}).status_code,200)
        current = self.get().json()["report"]
        self.assertEqual((current["status"],current["summary"]["profit_after_non_operating"]),("PENDING",None))
        self.assertTrue(any(r["amount"]=="99.00" and r["issues"] for r in current["expenses"]))
