"""用真实 Session 和 CSRF 验证统一工作台的财务读写、核销、归属和字段限制。"""
from datetime import date
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import Receivable, ReceivableAllocation, Reimbursement
from apps.finance.tests.test_receivables import ReceivableFixtures
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.org.models import Department
from apps.pm.models import Client as BrandClient, Project
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import confirm_settlement_feedback
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class FinanceWorkbenchTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("finance_root", PASSWORD, must_change_password=False)
        call_command("publish_workbench", apply=True, enable=True, verbosity=0)
        self.department = Department.objects.create(name="业务一部", code="finance_a")
        self.other = Department.objects.create(name="业务二部", code="finance_b")
        month = date(2026, 8, 1)
        brand = BrandClient.objects.create(client_code="C01", code_month=month, sequence_no=1, name="测试品牌",
                                          create_request_key="test-client", create_request_fingerprint="a"*64)
        self.projects = [Project.objects.create(
            client=brand, department=dept, project_code=f"P{n}", code_month=month, sequence_no=n,
            name=f"测试项目{n}", starts_on=month, create_request_key=f"prj-{n}", create_request_fingerprint="b"*64,
        ) for n, dept in enumerate((self.department, self.other), 1)]
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.admin.username).status_code, 200)
        self.url = "/api/finance/receivables/"

    def ar_body(self, project):
        return {"request_key":f"ar-{project.pk}", "receivable_no":f"AR-{project.pk}", "project_id":project.pk,
                "amount":"1000.00", "due_on":"2026-08-31", "recognized_on":"2026-08-01", "source_record_key":"ORIGIN"}

    def test_bank_withdrawal_needs_own_grant_and_original_department(self):
        """可登记认领不能代替撤销权；撤销权也不能跨部门办理。"""
        from apps.finance.services import bank_entries

        url = "/api/finance/bank-entries/"
        raw = dict(account_ref="CNY-A", bank_reference="TX-17", payer="合成客户",
                   amount="20.00", occurred_at="2025-10-30T23:15:00+08:00")
        row, _ = bank_entries.register(self.department.pk, self.admin.pk, raw)
        data = {"request_key":"withdraw-rights", "correction_reason":"错录"}
        for username, dept, rights, expected in (
            ("bank_entry", self.department, "view create claim", 403),
            ("bank_other", self.other, "view void_unclaimed", 403),
            ("bank_correct", self.department, "view void_unclaimed", 204),
        ):
            actor = create_operator(admin=self.admin, catalog=get_catalog(), username=username, password=PASSWORD,
                department=dept, department_ids=(dept.pk,), rights={"finance.bank_entry":rights}, menus=("finance.bank_entry",))
            self.assertEqual(sign_in(self.client, actor.username).status_code, 200)
            listing = self.client.get(url).json()["results"]
            self.assertEqual(any(r.get("can_void") for r in listing), expected == 204)
            result = submit(self.client, f"{url}{row.pk}/void_unclaimed/", data)
            self.assertEqual(result.status_code, expected, result.content)

    def test_withdraw_unclaimed_entry_and_correct_same_reference(self):
        """撤销不再计入日终收款，可重录正确流水，保留原记录和重送保护。"""
        from apps.finance.services import bank_entries
        from apps.finance.services.daily_finance import day_sources

        url = "/api/finance/bank-entries/"
        raw = dict(account_ref="CNY-A",bank_reference="TX-1",payer="合成客户",
                   amount="20.00",occurred_at="2025-10-30T23:15:00+08:00")
        original, _ = bank_entries.register(self.department.pk,self.admin.pk,raw)
        self.assertTrue(self.client.get(url).json()["results"][0]["can_void"])
        target = f"{url}{original.pk}/void_unclaimed/"
        data = {"request_key":"withdraw", "correction_reason":"错录金额"}
        self.assertEqual(submit(self.client, target, {**data,"correction_reason":" "}).status_code, 400)
        for _ in range(2):
            response = submit(self.client, target, data)
            self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(self.client.get(url).json()["count"], 0)
        withdrawn, = self.client.get(url, {"status":"void"}).json()["results"]
        self.assertEqual((withdrawn["id"],withdrawn["can_claim"],withdrawn["remaining"]),(original.pk,False,"0.00"))
        new, created = bank_entries.register(self.department.pk,self.admin.pk,dict(raw,amount="10.00"))
        self.assertTrue(created)
        sources, _ = day_sources("CNY-A",date(2025,10,30),date(2025,10,30))
        self.assertEqual(list(sources), [new])

    def test_receipt_confirmation_and_allocation(self):
        project = self.projects[0]
        self.assertEqual(submit(self.client, self.url, self.ar_body(project)).status_code, 204)
        ar_id = Receivable.objects.get().pk
        self.assertEqual(submit(self.client, f"{self.url}{ar_id}/confirm/", {}).status_code, 204)
        cash_url = "/api/finance/receipts/"
        body = {"request_key":"test-cash", "project_id":project.pk, "financial_record_key":"CASH-001",
                "collection_amount":"300.00","business_period_month":"2026-08-01",
                "settlement_period_month":"2026-08-01","occurred_at":"2026-08-03T09:00"}
        self.assertEqual(submit(self.client,cash_url,body).status_code,204)
        cash = SettlementFeedback.objects.get()
        self.assertEqual(submit(self.client,f"{cash_url}{cash.pk}/confirm/",{}).status_code,204)
        preview_url = f"{self.url}{ar_id}/allocation-preview/"
        proposal = {"amount": "300.00", "effective_on": "2026-08-03", "receipt_id": cash.pk}
        for _ in range(2):
            response = submit(self.client, preview_url, proposal)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"receipt_available": "300.00", "amount": "300.00",
                                               "max_allocatable": "300.00", "remaining_balance": "700.00"})
        over = submit(self.client, preview_url, {**proposal, "amount": "300.01"})
        self.assertEqual(over.status_code, 200)
        self.assertEqual(over.json(), {"receipt_available": "300.00", "amount": "300.01",
                                       "max_allocatable": "300.00", "remaining_balance": None})
        self.assertFalse(ReceivableAllocation.objects.exists())
        for invalid in ({"amount": "0"}, {"amount": "1.001"}, {"effective_on": "2026-08-02"}, {"receipt_id": True}):
            self.assertEqual(submit(self.client, preview_url, {**proposal, **invalid}).status_code, 400)
        self.assertEqual(submit(self.client,f"{self.url}{ar_id}/allocate/",{
            "request_key":"test-match","amount":"300.00","effective_on":"2026-08-03","receipt_id":cash.pk,
        }).status_code,204)
        detail = self.client.get(f"{self.url}{ar_id}/").json()
        used = submit(self.client, preview_url, proposal)
        self.assertEqual(used.status_code, 200)
        self.assertEqual(used.json(), {"receipt_available": "0.00", "amount": "300.00",
                                       "max_allocatable": "0.00", "remaining_balance": None})
        # 别的请求已占用这笔到账时，旧预览无法覆盖提交时的余额校验。
        stale = submit(self.client, f"{self.url}{ar_id}/allocate/", {**proposal, "request_key": "stale-preview"})
        self.assertEqual(stale.status_code, 400)
        self.assertEqual(ReceivableAllocation.objects.count(), 1)
        self.assertEqual(detail["balance"], "700.00")
        self.assertEqual(detail["movements"][0]["id"],ReceivableAllocation.objects.get().pk)
        prior = self.client.get(f"{self.url}{ar_id}/", {"as_of": "2026-08-02"}).json()
        self.assertEqual((prior["balance"], prior["age_days"], prior["overdue_days"], prior["movements"]),
                         ("1000.00", 1, 0, []))
        first_overdue = self.client.get(self.url, {"as_of": "2026-09-01"}).json()["results"][0]
        self.assertEqual((first_overdue["balance"], first_overdue["overdue_days"], first_overdue["aging_bucket"]),
                         ("700.00", 1, "DAYS_01_30"))

    def test_allocation_preview_respects_both_sources_and_preserves_existing_write_access(self):
        fixtures = ReceivableFixtures()
        ar = fixtures.create_receivable(self.projects[0], "PREVIEW-AR")
        cash = fixtures.cash(self.projects[0], "PREVIEW-CASH", date(2026, 10, 2), "100")
        foreign_cash = fixtures.cash(self.projects[1], "FOREIGN-CASH", date(2026, 10, 2), "100")
        preview = f"{self.url}{ar.pk}/allocation-preview/"
        values = {"amount": "10.01", "effective_on": "2026-10-03", "receipt_id": cash.pk}
        self.assertEqual(submit(self.client, preview, {**values, "receipt_id": foreign_cash.pk}).status_code, 400)
        rights = {"finance.receivable": "view allocate", "finance.receipt": "view"}
        for name, ar_rights, hidden in (
            ("preview_full", "view allocate", {}),
            ("preview_no_action", "view", {}),
            ("preview_hide_cash", "view allocate", {"finance.receipt": {"project_id", "status_code", "occurred_at"}}),
            ("preview_hide_balance", "view allocate", {"finance.receivable": {"project_id", "status_code", "recognized_on"}}),
        ):
            staff = create_operator(admin=self.admin, catalog=get_catalog(), username=name, password=PASSWORD,
                department=self.department, department_ids=(self.department.pk,), menus=set(rights),
                rights={**rights, "finance.receivable": ar_rights}, read_fields=hidden)
            self.assertEqual(sign_in(self.client, staff.username).status_code, 200)
            result = submit(self.client, preview, values)
            if name == "preview_full":
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["remaining_balance"], "989.99")
                denied = submit(self.client, preview, {**values, "receipt_id": foreign_cash.pk})
                self.assertEqual(denied.status_code, 403)
            else:
                self.assertEqual(result.status_code, 403)
                self.assertNotIn("receipt_available", result.json())
        # 最后一个账号具有核销写权、看不到应收余额，已有的核销动作仍可独立提交。
        self.assertFalse(ReceivableAllocation.objects.exists())
        self.assertEqual(submit(self.client, f"{self.url}{ar.pk}/allocate/",
                                {**values, "request_key": "limited-commit"}).status_code, 204)

    def test_current_receipt_choices_follow_confirmed_revisions_and_scope_before_paging(self):
        fixtures = ReceivableFixtures()
        received = date(2026, 10, 2)
        old = fixtures.cash(self.projects[0], "REVISED-RECEIPT", received, "100")
        revised = fixtures.cash(self.projects[0], "REVISED-RECEIPT", received, "150", prior=old, confirm=False)
        fixtures.cash(self.projects[1], "OUTSIDE-RECEIPT", received, "200")
        url = "/api/finance/receipts/"
        resource = "finance.receipt"
        staff = create_operator(admin=self.admin, catalog=get_catalog(), username="receipt_picker", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), menus={resource}, rights={resource: "view"})
        self.assertEqual(sign_in(self.client, staff.username).status_code, 200)

        def current_id():
            response = self.client.get(url, {"current": "1", "page_size": "1"})
            self.assertEqual(response.status_code, 200)
            page = response.json()
            self.assertEqual((page["count"], page["next"]), (1, None))
            return page["results"][0]["id"]

        self.assertEqual(current_id(), old.pk)
        confirm_settlement_feedback(revised.pk)
        self.assertEqual(current_id(), revised.pk)
        self.assertEqual({item["id"] for item in self.client.get(url).json()["results"]}, {old.pk, revised.pk})
        self.assertEqual(self.client.get(url, {"current": "0"}).status_code, 400)
        hidden = create_operator(admin=self.admin, catalog=get_catalog(), username="receipt_masked", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), menus={resource}, rights={resource: "view"},
            read_fields={resource: {"financial_record_key"}})
        self.assertEqual(sign_in(self.client, hidden.username).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url, {"current": "1"}).status_code, 403)

    def test_department_field_limits_and_menu_revocation(self):
        for p in self.projects:
            self.assertEqual(submit(self.client, self.url, self.ar_body(p)).status_code,204)
        catalog=get_catalog()
        staff=User.objects.create_user("finance_staff", PASSWORD, department=self.department,must_change_password=False)
        role=create_role(actor=self.admin,catalog=catalog,code="fin_team",name="部门应收查看")
        assign_role(actor=self.admin,catalog=catalog,role_id=role.pk,user_id=staff.pk)
        menus=("finance.receivable.menu.list",)
        replace_authorizations(actor=self.admin,catalog=catalog,role_id=role.pk,menus=menus,grants=(
            GrantRule("finance.receivable.action.view","DEPT",fields=(FieldRule("finance.receivable.field.amount","MASKED"),)),))
        client=Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client,staff.username).status_code,200)
        rows=client.get(self.url).json()
        self.assertEqual(rows["count"],1)
        self.assertEqual(rows["results"][0]["amount"],"***")
        self.assertNotIn("balance",rows["results"][0])
        outside=Receivable.objects.get(project=self.projects[1])
        self.assertEqual(client.get(f"{self.url}{outside.pk}/").status_code,403)
        self.assertEqual(submit(client,self.url,self.ar_body(self.projects[1])).status_code,403)
        replace_authorizations(actor=self.admin,catalog=catalog,role_id=role.pk,menus=menus,grants=())
        self.assertEqual(client.get(self.url).status_code,403)

    def test_reimbursement_lines_and_actor(self):
        hire_employee(full_name="测试经办人", employee_no="EXP001", hired_on=date(2026,8,1), assignment=AssignmentDetails(
            department_id=self.department.pk,employment_type_code=Assignment.EmploymentType.REGULAR))
        body = {"request_key":"test-reim","department_id":self.department.pk,"applicant_id":Employee.objects.get().pk,
                "reimbursement_date":"2026-08-15","company_name":"样例主体","voucher_no":"TEST-EXP",
                "attachment_count":0,"lines":[{"category_code":"MANAGEMENT","subcategory_code":"OFFICE","amount":"25.40"}]}
        url="/api/finance/reimbursements/"
        self.assertEqual(submit(self.client,url,body).status_code,204)
        row=Reimbursement.objects.get()
        self.assertEqual(row.created_by_id,self.admin.pk)
        self.assertEqual(self.client.get(f"{url}{row.pk}/").json()["lines"][0]["amount"],"25.40")

    def test_applicants_follow_dated_department_and_employment_before_pagination(self):
        url = "/api/finance/reimbursements/"
        first, second = [hire_employee(full_name="同名样本", employee_no=code, hired_on=date(2026, 8, 1),
                                      assignment=AssignmentDetails(self.department.pk, employment_type_code="REGULAR"))
                         for code in ("EXP-A", "EXP-B")]
        transfer_assignment(employment_id=first.pk, effective_on=date(2026, 8, 15),
                            assignment=AssignmentDetails(self.other.pk, employment_type_code="REGULAR"))
        leave_employment(employment_id=first.pk, left_on=date(2026, 8, 20))
        rehire_employee(employee_id=first.employee_id, employee_no="EXP-RETURN", hired_on=date(2026, 9, 1),
                       assignment=AssignmentDetails(self.other.pk, employment_type_code="REGULAR"))

        def choices(department, day, **extra):
            response = self.client.get(url + "applicants/", {"department_id": department.pk,
                                       "reimbursement_date": day, **extra})
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            return response.json()

        self.assertEqual(choices(self.department, "2026-07-31")["count"], 0)
        early = choices(self.department, "2026-08-14", page_size=1)
        self.assertEqual((early["count"], early["results"][0]["employee_no"]), (2, "EXP-A"))
        self.assertEqual(choices(self.department, "2026-08-14", page_size=1, page=2)["results"][0]["employee_id"],
                         second.employee_id)
        self.assertEqual(choices(self.department, "2026-08-15")["results"][0]["employee_id"], second.employee_id)
        for day in ("2026-08-15", "2026-08-20"):
            self.assertEqual(choices(self.other, day)["results"],
                             [{"employee_id": first.employee_id, "employee_no": "EXP-A", "full_name": "同名样本"}])
        self.assertEqual(choices(self.other, "2026-08-21")["count"], 0)
        self.assertEqual(choices(self.other, "2026-09-01")["results"],
                         [{"employee_id": first.employee_id, "employee_no": "EXP-RETURN", "full_name": "同名样本"}])
        body = {"company_name": "样例主体", "request_key": "dated-applicant", "applicant_id": first.employee_id,
                "department_id": self.department.pk, "reimbursement_date": "2026-08-20", "voucher_no": "DATED",
                "attachment_count": 0, "lines": [{"category_code": "MANAGEMENT", "subcategory_code": "OFFICE", "amount": "1"}]}
        self.assertEqual(submit(self.client, url, body).status_code, 403)
        self.assertFalse(Reimbursement.objects.exists())
        self.assertEqual(submit(self.client, url, {**body, "department_id": self.other.pk}).status_code, 204)

    def test_applicants_require_scoped_source_fields_and_number_entry_preserves_original_access(self):
        job = hire_employee(full_name="报销人甲", employee_no="EXP-LIMIT", hired_on=date(2026, 8, 1),
                            assignment=AssignmentDetails(self.department.pk, employment_type_code="REGULAR"))
        url = "/api/finance/reimbursements/"
        params = {"department_id": self.department.pk, "reimbursement_date": "2026-08-03"}
        for query in ({**params, "reimbursement_date": "20260803"}, {**params, "department_id": "oops"},
                      {**params, "department_id": [self.department.pk, self.other.pk]}):
            self.assertEqual(self.client.get(url + "applicants/", query).status_code, 400)
        source_fields = {"employee_id", "department_id", "hired_on", "left_on", "effective_on", "full_name"}
        for username, allowed in (("exp_lookup", source_fields), ("exp_number", source_fields - {"left_on"})):
            operator = create_operator(admin=self.admin, catalog=get_catalog(), username=username, password=PASSWORD,
                department=self.department, department_ids=(self.department.pk,), menus={"finance.reimbursement"},
                rights={"finance.reimbursement": "view create", "hr.employee": "view"},
                read_fields={"hr.employee": allowed, "finance.reimbursement": {"applicant_id", "department_id"}})
            self.assertEqual(sign_in(self.client, operator.username).status_code, 200)
            response = self.client.get(url + "applicants/", params)
            if username == "exp_lookup":
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["results"], [{"employee_id": job.employee_id, "full_name": "报销人甲"}])
                self.assertEqual(self.client.get(url + "applicants/", {**params, "department_id": self.other.pk}).status_code, 403)
            else:
                self.assertEqual(response.status_code, 403)
        body = {**params, "applicant_id": job.employee_id, "company_name": "样例主体", "voucher_no": "KNOWN-ID",
                "request_key": "known-id", "attachment_count": 0,
                "lines": [{"category_code": "MANAGEMENT", "subcategory_code": "OFFICE", "amount": "9"}]}
        self.assertEqual(submit(self.client, url, body).status_code, 204)
        row = self.client.get(url + str(Reimbursement.objects.get().pk) + "/").json()
        self.assertEqual(row["applicant_id"], job.employee_id)
        self.assertNotIn("applicant_name_snapshot", row)
        self.assertNotIn("department_name_snapshot", row)
