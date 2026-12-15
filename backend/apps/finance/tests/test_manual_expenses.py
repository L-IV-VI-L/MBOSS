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

    def test_withdraw_latest_expense_draft_and_reenter(self):
        """同一凭证行重新登记须追加版本，撤销操作保留原单、原因和版本校验。"""
        source = self.body()
        self.post("", source)
        first = ManualExpense.objects.get()
        path = f"{first.pk}/"
        data = {"request_key":"withdraw", "action_version":self.detail(first.pk)["action_version"],
                "correction_reason":"录入金额错误"}
        self.assertIn("void_draft", self.detail(first.pk)["actions"])
        self.post(path+"void_draft/", {**data,"correction_reason":" "}, 400)
        self.post(path+"void_draft/", data)
        self.post(path+"void_draft/", data)
        self.post(path+"void_draft/", {**data,"correction_reason":"其他原因"}, 400)
        detail = self.detail(first.pk)
        self.assertEqual(detail["status_code"], "VOID")
        self.assertNotIn("confirm", detail["actions"])
        self.assertEqual(FinancialAction.objects.get(request_key="withdraw").reason, "录入金额错误")
        self.post(path+"confirm/", {"request_key":"old","action_version":detail["action_version"]}, 400)
        fields = ("period_month","expense_subject","amount","bearer_code","source_reference")
        corrected = {key:source[key] for key in fields}
        corrected.update(request_key="new", amount="150.00", correction_reason="补正确金额",
                         action_version=detail["action_version"])
        self.post(path+"revise/", corrected)
        new = ManualExpense.objects.get(supersedes=first)
        self.post(f"{new.pk}/confirm/", {"request_key":"ok", "action_version":self.detail(new.pk)["action_version"]})
        self.assertEqual(self.detail(first.pk)["status_code"], "VOID")
        self.assertNotIn("void_draft", self.detail(new.pk)["actions"])
        self.post(f"{new.pk}/void_draft/", {**data, "request_key":"late",
                  "action_version":self.detail(new.pk)["action_version"]}, 400)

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

    def room_command(self, row, action, key, **data):
        payload = {"action_version":self.detail(row.pk)["action_version"],"request_key":key,**data}
        path = f"{row.pk}/{action}/"
        self.post(path,payload)
        self.post(path,payload)

    def test_room_rent_reconciles_two_projects_and_revises_month(self):
        from decimal import Decimal
        from apps.finance.services import manual_expenses
        from apps.finance.services.operating_expense_sources import collect_expense_evidence
        from apps.pm.close_source_detail import source_target
        from apps.pm.models import ExpenseAllocation, MonthResultSource
        from apps.pm.services.close_review import ClosingSources
        from apps.pm.services.expense_allocation import record_expense_allocation
        from apps.rbac.services.policy import for_user
        from django.core.exceptions import ValidationError
        a,b=self.projects
        va,vb=[self.add_version(p,p.department,8,1) for p in (a,b)]
        nov,dec=date(2026,11,1),date(2026,12,1)
        rooms=[{"number":str(101+i),"use":"PROJECT","project_id":p.pk} for i,p in enumerate((a,a,b))]
        body=self.body(amount="12000",expense_subject="RENT_UTILITIES_RENOVATION",bearer_code="ROOMS",rent_rooms=rooms)
        self.post("",body)
        first=ManualExpense.objects.get()
        self.assertNotIn("rent_rooms",self.client.get(self.url_base).json()["results"][0])
        self.assertEqual([r["amount"] for r in self.detail(first.pk)["rent_rooms"]],["4000.00"]*3)
        self.room_command(first,"confirm","rent-post")
        first.refresh_from_db()
        def used(version,month):
            return [(f.component, str(f.amount)) for f in ClosingSources(version,month).expenses]
        self.assertEqual(used(va,nov),[("MANAGEMENT_COST","8000.00")])
        self.assertEqual(used(vb,nov),[("MANAGEMENT_COST","4000.00")])
        def report(month):
            return collect_expense_evidence(period_month=month,reimbursements=[],manual_versions=manual_expenses.rows(),
                                           map_item=lambda *_:"RENT")
        original,=report(nov)
        self.assertEqual((original.amount,original.project_expense_input_id,original.project_allocation_id),
                         (Decimal("12000"),first.project_expense_id,first.rent_allocation_id))
        self.assertEqual(ExpenseAllocation.objects.count(),1)
        with self.assertRaisesMessage(ValidationError,"经营费用补录"):
            record_expense_allocation(expense_input_id=first.project_expense_id,request_key="manual-share",basis="另行填写",
                shares=[{"project_id":a.pk,"amount":"12000"}],supersedes_id=first.rent_allocation_id,correction_reason="改份额")
        second_rooms=[rooms[0],{"number":"102","use":"VACANT"},{"number":"103","use":"PENDING"}]
        self.room_command(first,"revise","rent-edit",period_month="2026-12-01",amount="-100.01",
            expense_subject=body["expense_subject"],bearer_code="ROOMS",rent_rooms=second_rooms,
            source_reference="退租冲回",correction_reason="按十二月实际房间和退款单更正")
        self.assertEqual(used(va,nov),[("MANAGEMENT_COST","8000.00")])
        self.assertFalse(report(dec))
        second=ManualExpense.objects.get(supersedes=first)
        self.room_command(second,"confirm","rent-post-2")
        second.refresh_from_db()
        self.assertFalse(used(va,nov) or used(vb,nov) or used(vb,dec) or report(nov))
        self.assertEqual(used(va,dec),[("MANAGEMENT_COST","-33.34")])
        self.assertEqual([r["amount"] for r in second.rent_rooms],["-33.34","-33.34","-33.33"])
        self.assertEqual(second.rent_allocation.unallocated_amount,Decimal("-66.67"))
        self.assertEqual(report(dec)[0].amount,Decimal("-100.01"))
        self.assertEqual(second.rent_allocation.supersedes_id,first.rent_allocation_id)
        line=MonthResultSource(source_kind_code="SHARED_EXPENSE",expense_input_id=first.project_expense_id,
                               expense_allocation_id=first.rent_allocation_id,basis_snapshot={"source_system_code":"FIN_MANUAL_EXPENSE"})
        view,old,_=source_target(for_user(self.admin),line)
        self.assertEqual((old.pk,view.present(old)["rent_rooms"][1]["project_id"]),(first.pk,a.pk))

    def test_rent_validates_room_identity_and_project_visibility(self):
        project=self.projects[1]
        body=self.body(expense_subject="RENT_UTILITIES_RENOVATION",bearer_code="ROOMS")
        for rooms in ([],[{"number":"101","use":"VACANT"},{"number":"１０１","use":"PENDING"}],
                      [{"number":" ","use":"VACANT"}],[{"number":"A","use":"PROJECT"}],
                      [{"number":"B","use":"VACANT","amount":"55"}]):
            self.post("",{**body,"rent_rooms":rooms},400)
        rooms=[{"number":"B","use":"PROJECT","project_id":project.pk}]
        self.post("",{**body,"rent_rooms":rooms},400)
        self.add_version(project,project.department,8,1)
        self.post("",{**body,"rent_rooms":rooms})
        row=ManualExpense.objects.get()
        user=create_operator(admin=self.admin,catalog=get_catalog(),username="finance_rent_ordinary",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),company_resources=(RESOURCE,),
            rights={RESOURCE:"view create revise confirm","pm.project":"view"},menus=(RESOURCE,))
        self.assertEqual(sign_in(self.client,user.username,PASSWORD).status_code,200)
        self.assertNotIn("rent_rooms",self.detail(row.pk))
        self.assertNotIn("confirm",self.detail(row.pk).get("actions",[]))
        self.post(f"{row.pk}/confirm/",{"request_key":"foreign","action_version":"stale"},403)
        self.post("",{**body,"voucher_line":2,"request_key":"foreign-write","rent_rooms":rooms},403)
        empty=self.body(voucher_line=2,request_key="empty-room",amount="0",bearer_code="ROOMS",
                        expense_subject=body["expense_subject"],rent_rooms=[{"number":"A","use":"VACANT"}])
        self.post("",empty)
        own=ManualExpense.objects.get(voucher_line=2)
        self.room_command(own,"confirm","zero-rent")
        self.assertEqual(self.detail(own.pk)["rent_rooms"][0]["amount"],"0.00")

    def test_depreciation_uses_manual_original_in_project_management_cost(self):
        from apps.pm.services.close_review import ClosingSources
        project=self.projects[0]
        version=self.add_version(project,project.department,8,1)
        self.post("",self.body(bearer_code="PROJECT",project_id=project.pk,expense_subject="EQUIPMENT",
            project_detail="DEPRECIATION",amount="380.50",source_reference="固定资产台账 11 月设备折旧"))
        original=ManualExpense.objects.get()
        self.room_command(original,"confirm","depr-confirm")
        fact,=ClosingSources(version,date(2026,11,1)).expenses
        self.assertEqual((fact.row.expense_category_code,fact.component,str(fact.amount)),("DEPRECIATION","MANAGEMENT_COST","380.50"))

    def test_rent_rechecks_monthly_project_version_before_posting(self):
        project=self.projects[0]
        self.add_version(project,project.department,8,1)
        rooms=[{"number":"301","use":"PROJECT","project_id":project.pk}]
        body=self.body(bearer_code="ROOMS",rent_rooms=rooms,expense_subject="RENT_UTILITIES_RENOVATION")
        self.post("",body)
        original=ManualExpense.objects.get()
        current=self.add_version(project,project.department,11,2)
        self.post(f"{original.pk}/confirm/",{"action_version":self.detail(original.pk)["action_version"],"request_key":"stale-rent"},400)
        self.assertFalse(ExpenseInput.objects.exists())
        self.room_command(original,"revise","refresh-rooms",amount=body["amount"],period_month=body["period_month"],
            expense_subject=body["expense_subject"],bearer_code="ROOMS",source_reference="核对最新项目档案",correction_reason="重新核对项目")
        latest=ManualExpense.objects.get(supersedes=original)
        self.add_version(project,project.department,9,3)
        self.room_command(latest,"confirm","post-rechecked")
        latest.refresh_from_db()
        self.assertEqual(latest.rent_allocation.shares_snapshot[0]["project_version_id"],current.pk)
