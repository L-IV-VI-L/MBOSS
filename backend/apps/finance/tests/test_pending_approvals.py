"""普通审批账号按当前轮次、审批步骤、跨部门明细权限查询报销待办。"""
from datetime import date
from django.test import Client, TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import Reimbursement
from apps.finance.services.reimbursements import record_reimbursement
from apps.finance.tests import test_workbench
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.rbac.models import Role
from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class PendingApprovalTests(TestCase):
    code = "finance.reimbursement"
    reimbursement_url = "/api/finance/reimbursements/"
    counter = reimbursement_url + "pending-approval-count/"

    def setUp(self):
        test_workbench.FinanceWorkbenchTests.setUp(self)
        self.employee = hire_employee(full_name="待办样本", employee_no="EXP-PENDING",
            hired_on=date(2026, 8, 1), assignment=AssignmentDetails(department_id=self.department.pk,
            employment_type_code=Assignment.EmploymentType.REGULAR)).employee
        self.catalog = get_catalog()

    def expense(self, key, *, projects=(None,), state="DRAFT"):
        row = record_reimbursement(company_name="样本", department_id=self.department.pk, applicant_id=self.employee.pk,
            reimbursement_date=date(2026, 8, 15), voucher_no=key, request_key=key, attachment_count=0,
            lines=[{"category_code":"MANAGEMENT","subcategory_code":"OFFICE","amount":"12","project_id":project}
                   for project in projects], actor_id=self.admin.pk)
        # 部分用例模拟此前已在队列中的单据；待办不依赖上线后才写入的指派记录。
        if state != "DRAFT":
            Reimbursement.objects.filter(pk=row.pk).update(status_code=state, approval_round=1)
        return row.pk

    def operator(self, name, actions, department_ids=None, fields=None):
        create_operator(admin=self.admin, catalog=self.catalog, username=name, password=PASSWORD, department=self.department,
            department_ids=department_ids or (self.department.pk,), rights={self.code:actions}, menus={self.code},
            read_fields={self.code:fields} if fields is not None else None)
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client,name).status_code,200)
        return client

    def check(self, client, expected):
        count = client.get(self.counter)
        self.assertEqual((count.status_code, count.json()), (200, {"count":len(expected)}))
        page = client.get(self.reimbursement_url, {"pending_approval":"1"})
        self.assertEqual(page.status_code,200)
        self.assertEqual(page.json()["count"], len(expected))
        self.assertEqual([row["id"] for row in page.json()["results"]], sorted(expected, reverse=True))

    def act(self, client, pk, action, key, **extra):
        base = f"{self.reimbursement_url}{pk}/"
        version = client.get(base).json()["action_version"]
        self.assertEqual(submit(client,base+action+"/",{"action_version":version,"request_key":key,**extra}).status_code,204)

    def test_round_return_and_handoff_to_each_authorized_step(self):
        accounts = [self.operator("pending_"+action, "view send_back "+action) for action in
                    ("dept_approve","lead_approve","finance_approve","general_approve")]
        dept, lead, finance, general = accounts
        pk = self.expense("return-round")
        self.check(dept,[])
        self.act(self.client,pk,"submit","submit-1")
        self.check(dept,[pk])
        self.check(lead,[])
        self.act(dept,pk,"dept_approve","dept-1")
        self.check(dept,[])
        self.check(lead,[pk])
        self.act(lead,pk,"send_back","back",correction_reason="补单")
        self.check(lead,[])
        self.act(self.client,pk,"submit","submit-2")
        self.check(dept,[pk])
        self.act(dept,pk,"dept_approve","dept-2")
        self.act(lead,pk,"lead_approve","lead-2")
        self.check(finance,[pk])
        self.act(finance,pk,"finance_approve","finance-2")
        self.check(general,[pk])
        self.act(general,pk,"general_approve","general-2")
        self.check(general,[])
        self.assertEqual(self.client.get(f"{self.reimbursement_url}{pk}/").json()["approval_round"],2)

    def test_scope_across_project_lines_fields_and_revocation(self):
        direct = self.expense("direct",state="DEPARTMENT")
        mixed = self.expense("mixed",projects=(self.projects[0].pk,self.projects[1].pk),state="DEPARTMENT")
        reviewer = self.operator("pending_scoped","view dept_approve")
        self.check(reviewer,[direct])
        # 普通列表、无菜单动作、跨项目逐行读取和审批写入仍各按原授权。
        self.assertEqual(reviewer.get(self.reimbursement_url).json()["count"],2)
        role = Role.objects.get(code="pending_scoped")
        dept, other = self.department.pk,self.other.pk
        fields = [f.key for f in self.catalog.resources[self.code].fields if f.needs_permission]
        def view(scope, names):
            return GrantRule(self.code+".action.view","CUSTOM",(scope,),tuple(
                FieldRule(self.code+".field."+k,"PLAIN") for k in names))
        approve = GrantRule(self.code+".action.dept_approve","CUSTOM",(dept,other))
        # 项目归属是另一个部门。即便该步骤动作覆盖两处，该处的隐藏金额仍会挡住整单。
        from apps.rbac.services.authorization import assign_role, create_role
        from apps.core.models import User
        other_role = create_role(actor=self.admin,catalog=self.catalog,code="pending_other",name="跨部门明细",protected=True)
        assign_role(actor=self.admin,catalog=self.catalog,role_id=other_role.pk,user_id=User.objects.get(username=role.code).pk)
        replace_authorizations(actor=self.admin,catalog=self.catalog,role_id=role.pk,grants=(view(dept,fields),approve))
        replace_authorizations(actor=self.admin,catalog=self.catalog,role_id=other_role.pk,
            grants=(view(other,[key for key in fields if key!="line_amount"]),))
        self.check(reviewer,[direct])
        replace_authorizations(actor=self.admin,catalog=self.catalog,role_id=other_role.pk,grants=(view(other,fields),))
        self.check(reviewer,[direct,mixed])
        # 旧会话立即收回审批动作；已具备查看菜单仍然只读。
        replace_authorizations(actor=self.admin,catalog=self.catalog,role_id=role.pk,
            grants=(view(dept,fields),), menus=(self.code+".menu.list",))
        self.check(reviewer,[])
        version = self.client.get(f"{self.reimbursement_url}{direct}/").json()["action_version"]
        self.assertEqual(submit(reviewer,f"{self.reimbursement_url}{direct}/dept_approve/",{"action_version":version,"request_key":"revoked"}).status_code,403)

    def test_count_precedes_pagination_and_ignores_drafts_and_read_only_roles(self):
        first = self.expense("page-one",state="DEPARTMENT")
        second = self.expense("page-two",state="DEPARTMENT")
        self.expense("later",state="GENERAL")
        self.expense("unsubmitted")
        reviewer=self.operator("page_reviewer","view dept_approve")
        self.check(reviewer,[first,second])
        page = reviewer.get(self.reimbursement_url,{"pending_approval":"1","page_size":"1","page":"2"}).json()
        self.assertEqual((page["count"], [row["id"] for row in page["results"]]), (2,[first]))
        self.check(self.operator("pending_reader","view"),[])
        menus_only = self.operator("pending_menu","")
        self.assertEqual(menus_only.get(self.counter).json(),{"count":0})
        self.assertEqual(menus_only.get(self.reimbursement_url,{"pending_approval":"1"}).status_code,403)
        self.assertEqual(self.client.get(self.counter+"?department=1").status_code,400)
        self.assertEqual(reviewer.get(self.reimbursement_url+"?pending_approval=2").status_code,400)
        self.assertEqual(reviewer.get(self.reimbursement_url+"?pending_approval=1&pending_approval=1").status_code,400)
        self.assertEqual(reviewer.get(f"{self.reimbursement_url}{first}/?pending_approval=1").status_code,400)
        self.assertEqual(Client().get(self.counter).status_code,401)
