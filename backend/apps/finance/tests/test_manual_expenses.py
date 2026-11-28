"""费用原单经正式会话办理，核验六类科目、申请重送、更正及跨部门字段权限。"""
from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.manual_expense_declaration import FIELDS, RESOURCE
from apps.finance.models import FinancialAction, ManualExpense
from apps.finance.tests import test_project_income_workbench, test_workbench
from apps.pm.models import ExpenseInput
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ManualExpenseTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    add_version = test_project_income_workbench.ProjectIncomeLedgerTests.add_version
    url_base = "/api/finance/manual-expenses/"

    def body(self, **changes):
        return {"entity_name":"示例公司", "voucher_no":"银付11", "voucher_line":1,
                "period_month":"2026-11-01", "expense_subject":"HANDLING_FEE", "amount":"120.35",
                "bearer_code":"COMPANY", "source_reference":"银行回单第 1 行", "request_key":"register", **changes}

    def post(self, path, body, status=204):
        response = submit(self.client, self.url_base+path, body)
        self.assertEqual(response.status_code,status,response.content)

    def detail(self, pk):
        response = self.client.get(f"{self.url_base}{pk}/")
        self.assertEqual(response.status_code,200,response.content)
        return response.json()

    def test_all_six_subjects_and_origin_lines(self):
        for n, subject in enumerate(ManualExpense.Subject.values,1):
            body = self.body(voucher_line=n, expense_subject=subject, request_key=str(n))
            self.post("",body)
            self.post("",body)
        self.post("",self.body(request_key="duplicate"),400)
        self.post("",self.body(amount="15",request_key="1"),400)
        self.assertEqual(ManualExpense.objects.count(),6)
        self.assertEqual(FinancialAction.objects.filter(resource=RESOURCE).count(),6)
        items = self.client.get(self.url_base, {"period_month":"2026-11","page_size":2,"page":2}).json()
        self.assertEqual((items["count"],len(items["results"])),(6,2))
        self.assertCountEqual(items["capabilities"]["expense_bearers"], ManualExpense.Bearer.values)
        self.assertEqual(self.client.get(self.url_base,{"period_month":"2026-12"}).json()["count"],0)
        for change in ({"amount":"0.123"}, {"expense_subject":"OTHER"}, {"bearer_code":"PROJECT"},
                       {"bearer_code":"DEPARTMENT"}, {"bearer_code":"COMPANY","department_id":self.department.pk},
                       {"period_month":"2026-11-15"}, {"voucher_line":0}):
            self.post("",self.body(**change),400)

    def test_revision_confirmation_and_replay(self):
        data = self.body()
        self.post("",data)
        first = ManualExpense.objects.get()
        target = str(first.pk)+"/"
        form = {"request_key":"confirm", "action_version":self.detail(first.pk)["action_version"]}
        self.post(target+"confirm/", form)
        self.post(target+"confirm/", form)
        original = self.detail(first.pk)
        self.assertEqual((original["status_code"],original["amount"]),("CONFIRMED","120.35"))
        keys = ("period_month","expense_subject","amount","bearer_code","source_reference")
        corrected = {key:data[key] for key in keys}
        corrected.update(amount="129.08",period_month="2026-12-01", bearer_code="DEPARTMENT",
                         department_id=self.department.pk, correction_reason="核对新回单",
                         action_version=original["action_version"], request_key="revise")
        self.post(target+"revise/",corrected)
        self.post(target+"revise/",corrected)
        self.post(target+"revise/",{**corrected,"request_key":"stale"},400)
        self.assertEqual(self.detail(first.pk)["status_code"],"CONFIRMED")
        new = ManualExpense.objects.get(supersedes=first)
        self.post(str(new.pk)+"/confirm/", {"request_key":"post2", "action_version":self.detail(new.pk)["action_version"]})
        self.assertEqual(self.detail(first.pk)["status_code"],"SUPERSEDED")
        self.assertEqual((self.detail(new.pk)["amount"],self.detail(new.pk)["department_name"]),("129.08",self.department.name))
        self.assertFalse(ExpenseInput.objects.exists())

    def test_project_department_permissions_and_hidden_amount(self):
        project = self.projects[0]
        self.add_version(project,self.department,8,1)
        self.post("",self.body(bearer_code="PROJECT",project_id=project.pk))
        project_line = ManualExpense.objects.get()
        self.post("",self.body(voucher_line=2,request_key="company"))
        self.post("",self.body(voucher_line=3,bearer_code="UNASSIGNED",request_key="pending"))
        self.assertEqual((project_line.project_name,project_line.department_id),(project.name,self.department.pk))
        rights = {RESOURCE:"view create confirm revise","hr.department":"view","pm.project":"view"}
        actor = create_operator(admin=self.admin,catalog=get_catalog(),username="manual_expense_local",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights=rights,menus=(RESOURCE,),
            read_fields={RESOURCE:set(FIELDS)-{"amount"}})
        self.assertEqual(sign_in(self.client,actor.username,PASSWORD).status_code,200)
        listing = self.client.get(self.url_base).json()
        self.assertEqual(listing["count"],1)
        self.assertCountEqual(listing["capabilities"]["expense_bearers"], ["PROJECT","DEPARTMENT"])
        row, = listing["results"]
        self.assertNotIn("amount",row)
        self.assertNotIn("confirm",row.get("actions",[]))
        self.post(str(project_line.pk)+"/confirm/", {"request_key":"blind","action_version":"invalid"},403)
        self.post("",self.body(voucher_line=4,request_key="out"),403)
        self.post("",self.body(voucher_line=5,request_key="out-project",bearer_code="PROJECT",project_id=self.projects[1].pk),403)
