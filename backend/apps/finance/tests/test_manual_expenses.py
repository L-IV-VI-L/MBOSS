"""按原单检验财务科目、费用归属、更正、申请重送与跨部门字段权限。"""
from datetime import date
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

    def test_all_subjects_and_origin_lines(self):
        for n, subject in enumerate(ManualExpense.Subject.values,1):
            body = self.body(voucher_line=n, expense_subject=subject, request_key=str(n))
            self.post("",body)
            self.post("",body)
        self.post("",self.body(request_key="duplicate"),400)
        self.post("",self.body(amount="15",request_key="1"),400)
        count = len(ManualExpense.Subject.values)
        self.assertEqual(ManualExpense.objects.count(),count)
        self.assertEqual(FinancialAction.objects.filter(resource=RESOURCE).count(),count)
        items = self.client.get(self.url_base, {"period_month":"2026-11","page_size":2,"page":2}).json()
        self.assertEqual((items["count"],len(items["results"])),(count,2))
        self.assertCountEqual(items["capabilities"]["expense_bearers"], ManualExpense.Bearer.values)
        self.assertEqual(self.client.get(self.url_base,{"period_month":"2026-12"}).json()["count"],0)
        for change in ({"amount":"0.123"}, {"expense_subject":"MISSING"}, {"bearer_code":"PROJECT"},
                       {"bearer_code":"DEPARTMENT"}, {"bearer_code":"COMPANY","department_id":self.department.pk},
                       {"period_month":"2026-11-15"}, {"voucher_line":0}):
            self.post("",self.body(**change),400)

    def test_project_ad_cost_transfers_to_company_only_after_confirmation(self):
        from apps.pm.services.close_review import ClosingSources
        project = self.projects[0]
        version = self.add_version(project, self.department, 8, 1)
        month = date(2026, 11, 1)
        facts = self.body(project_id=project.pk, expense_subject="DOUYIN_ADS", source_reference="千川十一月消耗单")
        del facts["bearer_code"]
        self.post("", facts)
        row = ManualExpense.objects.get()
        def confirm(record, key):
            payload = {"request_key":key, "action_version":self.detail(record.pk)["action_version"]}
            self.post(f"{record.pk}/confirm/", payload)
            self.post(f"{record.pk}/confirm/", payload)
        confirm(row, "project-confirm")
        source, = ClosingSources(version, month).expenses
        self.assertEqual((source.row.assignment_code, source.component, str(source.amount)), ("DIRECT","SALES_COST","120.35"))
        self.assertEqual(ExpenseInput.objects.count(), 1)
        corrected = {key:facts[key] for key in ("period_month","expense_subject","amount","source_reference")}
        corrected.update(bearer_code="COMPANY", correction_reason="该次投放由公司承担",
                         request_key="to-company", action_version=self.detail(row.pk)["action_version"])
        self.post(f"{row.pk}/revise/", corrected)
        self.assertEqual(len(ClosingSources(version, month).expenses),1)
        new = ManualExpense.objects.get(supersedes=row)
        confirm(new, "company-confirm")
        self.assertFalse(ClosingSources(version, month).expenses)
        self.assertEqual(self.detail(row.pk)["status_code"], "SUPERSEDED")
        self.assertEqual(self.detail(new.pk)["bearer_code"], "COMPANY")
        from apps.pm.close_source_detail import source_target
        from apps.pm.models import MonthResultSource
        from apps.rbac.services.policy import for_user
        line = MonthResultSource(source_kind_code="EXPENSE", expense_input_id=source.row.pk,
                                 basis_snapshot={"source_system_code":"FIN_MANUAL_EXPENSE"})
        view, original, title = source_target(for_user(self.admin), line)
        self.assertEqual((title, original.pk, view.present(original)["status_code"]), ("所用经营费用原单", row.pk, "SUPERSEDED"))
        self.assertEqual(self.client.get(self.url_base, {"voucher_no":row.voucher_no}).json()["count"], 2)
        self.assertEqual(self.client.get(self.url_base, {"voucher_no":"无此回单"}).json()["count"],0)
        blank = self.body(voucher_line=2, request_key="no-reason", source_reference=" ")
        del blank["bearer_code"]
        self.post("", blank, 400)
        self.post("", {**blank, "source_reference":"公司购置", "request_key":"auto-company"})
        self.assertEqual(ManualExpense.objects.get(voucher_line=2).bearer_code, "COMPANY")
        self.post("", self.body(voucher_line=3,request_key="no-note",project_id=project.pk,bearer_code="PROJECT",
                               expense_subject="OTHER",project_detail="OTHER",source_reference=" "),400)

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
