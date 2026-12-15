"""正式 Session 下验证工资历史归属、有效实发、按行字段授权与成功审计。"""

from datetime import date, timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.models import Assignment, PayrollBatch
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.hr.services.employee_numbers import change_employee_number
from apps.hr.services.employee_profiles import update_employee_profile
from apps.hr.services.payroll import (
    FeedbackSource, confirm_payroll_gross, confirm_payroll_net, confirmed_net_amount, confirmed_payroll_amount, create_payroll_batch,
    confirm_payroll_adjustment, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WorkbenchPayrollTests(TestCase):
    month = date(2026, 10, 1)
    end = date(2026, 11, 1)
    path = "/api/hr/payroll/"

    def setUp(self):
        self.root = User.objects.create_superuser("payroot", PASSWORD, must_change_password=False)
        self.reader = User.objects.create_user("payreader", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="ONE", name="原计薪部门")
        self.other = Department.objects.create(code="TWO", name="其他部门")
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.reader.username).status_code, 200)
        self.batch = self.new_batch()
        self.job, self.row, self.attendance, self.social = self.payroll("101", self.dept)
        _, self.outside, _, _ = self.payroll("202", self.other)

    def new_batch(self, previous=None):
        return create_payroll_batch(batch_code="RBAC-PAY", period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, batch_kind_code=PayrollBatch.Kind.REGULAR,
                                    supersedes_id=previous.pk if previous else None, change_reason="更正" if previous else "")

    def payroll(self, code, dept, *, wage="650.00", personal="30.00", tax="20.00"):
        job = hire_employee(full_name="测试人员" + code, employee_no=code, hired_on=self.month,
                            assignment=AssignmentDetails(dept.pk, "运营", Assignment.EmploymentType.REGULAR,
                                                         position_grade_level=0))
        confirm_wage_standard(record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "底薪", "amount": wage, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=code, source_version_key="1",
        ).pk)
        attendance = confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month, unit_code="DAY",
            required_units="20", credited_units="20", source=AttendanceSource("MANUAL", code, "1"),
        ).pk)
        gross = confirm_payroll_gross(prepare_payroll(batch_id=self.batch.pk, employment_id=job.pk, attendance_id=attendance.pk).pk)
        social = confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, source_system_code="FINANCE", source_record_key=code,
            source_version_key="1", personal_amount=personal, employer_amount="50.00",
        ).pk)
        return job, self.confirm_net(gross, social, tax), attendance, social

    def confirm_net(self, gross, social, tax_amount="20.00"):
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount=tax_amount,
                                  source=FeedbackSource("FINANCE", str(gross.pk), "1"))
        return confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=social.pk)

    def test_number_change_preserves_confirmed_pay_and_attendance(self):
        old_no, net = self.job.employee_no, confirmed_net_amount(self.row)
        with patch("apps.hr.services.employee_numbers.timezone.localdate", return_value=self.end):
            change_employee_number(employment_id=self.job.pk, employee_no="000153", actor_id=self.root.pk)
        self.row.refresh_from_db()
        self.attendance.refresh_from_db()
        self.assertEqual((self.attendance.employment_id, self.attendance.employment.employee_no), (self.job.pk, "000153"))
        self.assertEqual((self.row.employment_id, self.row.employee_no_snapshot), (self.job.pk, old_no))
        self.assertEqual(confirmed_net_amount(self.row), net)

    def grant(self, role, department, state, *, month=False):
        fields = [FieldRule("hr.payroll.field.net_amount", state)]
        if month:
            fields.append(FieldRule("hr.payroll.field.period_month", "PLAIN"))
        rule = GrantRule("hr.payroll.action.view", "CUSTOM", (department.pk,), tuple(fields))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=(rule,))
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)

    def test_history_hidden_masked_and_out_of_scope_do_not_decrypt(self):
        transfer_assignment(employment_id=self.job.pk, effective_on=self.end, change_reason="次月调动",
                            assignment=AssignmentDetails(self.other.pk, "运营", Assignment.EmploymentType.REGULAR))
        role = create_role(actor=self.root, catalog=self.catalog, code="limited", name="部门查询", protected=False)
        with patch("apps.hr.payroll_api.confirmed_net_amount", side_effect=AssertionError("未获明文授权")) as decrypt:
            self.assertEqual(self.client.get(self.path).status_code, 403)
            self.grant(role, self.dept, "HIDDEN")
            self.assertEqual(self.client.get(self.path).json()["results"], [{"id": self.row.pk}])
            self.assertEqual(self.client.get(self.path, {"period_month": "2026-10"}).status_code, 403)
            self.grant(role, self.dept, "MASKED")
            self.assertEqual(self.client.get(self.path).json()["results"], [{"id": self.row.pk, "net_amount": "***"}])
            decrypt.assert_not_called()
        with self.assertRaises(PermissionDenied):
            self.grant(role, self.dept, "PLAIN")
        events = AuditLog.objects.filter(actor=self.reader, resource_code="hr.payroll", action="policy.read")
        self.assertEqual(list(events.values_list("target_id", "detail")), [(str(self.row.pk), {"operation": "view"})])

    def test_gross_and_net_follow_confirmed_slip_and_independent_read_rights(self):
        # 用业务确认的数字从工资标准一直办到实发，再对照列表、原单和单字段授权。
        _, salary, _, _ = self.payroll("303", self.dept, wage="10000.00", personal="800.00", tax="200.00")
        sign_in(self.client, username=self.root.username)
        item = self.client.get(self.path, {"employee_no": "303"}).json()["results"][0]
        self.assertEqual((item["gross_amount"], item["net_amount"]), ("10000.00", "9000.00"))
        detail = self.client.get(f"{self.path}{salary.pk}/").json()
        self.assertEqual([detail[k] for k in ("gross_amount", "personal_social_amount", "tax_amount", "net_amount")],
                         ["10000.00", "800.00", "200.00", "9000.00"])

        role = create_role(actor=self.root, catalog=self.catalog, code="gross_reader", name="应发核对")
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)
        sign_in(self.client, username=self.reader.username)
        for state in ("PLAIN", "MASKED", "HIDDEN"):
            grant = GrantRule("hr.payroll.action.view", "CUSTOM", (self.dept.pk,),
                              (FieldRule("hr.payroll.field.gross_amount", state),))
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=(grant,))
            with patch("apps.hr.payroll_api.confirmed_net_amount", side_effect=AssertionError("实发未授权")), patch(
                    "apps.hr.payroll_api.confirmed_payroll_amount", wraps=confirmed_payroll_amount) as read_gross:
                rows = self.client.get(self.path).json()["results"]
            actual = next(row for row in rows if row["id"] == salary.pk)
            self.assertNotIn("net_amount", actual)
            self.assertEqual(actual.get("gross_amount"), {"PLAIN": "10000.00", "MASKED": "***"}.get(state))
            self.assertEqual(read_gross.call_count, len(rows) if state == "PLAIN" else 0)

    def test_plain_amount_decrypts_only_in_its_own_grant_and_requires_audit(self):
        plain = create_role(actor=self.root, catalog=self.catalog, code="payreview", name="授权核薪")
        masked = create_role(actor=self.root, catalog=self.catalog, code="payother", name="部门摘要", protected=False)
        self.grant(plain, self.dept, "PLAIN", month=True)
        self.grant(masked, self.other, "MASKED", month=True)
        with patch("apps.hr.payroll_api.confirmed_net_amount", wraps=confirmed_net_amount) as decrypt:
            page = self.client.get(self.path, {"period_month": "2026-10"}).json()
            self.assertEqual([(row["id"], row["net_amount"]) for row in page["results"]],
                             [(self.row.pk, "600.00"), (self.outside.pk, "***")])
            self.assertEqual([call.args[0].pk for call in decrypt.call_args_list], [self.row.pk])
        with patch("apps.infra.services.authorization_audit.record_read", side_effect=RuntimeError("测试审计失败")):
            failed = self.client.get(self.path)
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn("600.00", failed.content.decode())

    def test_income_calendar_enforces_identity_month_and_independent_amounts(self):
        role = create_role(actor=self.root, catalog=self.catalog, code="calendar", name="月度核对", protected=True)
        def grant(*keys):
            rule = GrantRule("hr.payroll.action.view", "CUSTOM", (self.dept.pk,), tuple(
                FieldRule("hr.payroll.field."+key, "PLAIN") for key in keys))
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=(rule,))

        grant("employee_no", "period_month", "net_amount")
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)
        base = f"{self.path}{self.row.pk}/"
        url = base+"income-calendar/"
        self.assertIn("detail", self.client.get(self.path).json()["results"][0]["actions"])
        self.assertEqual(self.client.get(base).json()["income_calendar"]["period_month"], "2026-10")
        with patch("apps.hr.payroll_api.confirmed_payroll_amount", side_effect=AssertionError("应发未授权")):
            answer = self.client.get(url, {"period_month":"2026-10"})
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertEqual(answer.json()["results"], [{"id":self.row.pk, "employee_no":"101", "net_amount":"600.00"}])
        self.assertEqual(answer.json()["totals"], [])
        self.assertIn("no-store", answer["Cache-Control"])
        self.assertTrue(AuditLog.objects.filter(actor=self.reader, target_id=str(self.row.pk), action="policy.read").exists())
        self.assertEqual(self.client.get(url, {"period_month":"2026-11"}).json()["count"], 0)
        for params in ({"employee_id":self.outside.employee_id}, {"period_month":"2026-10-01"}, {"period_month":["2026-10","2026-11"]}):
            self.assertEqual(self.client.get(url, params).status_code, 400)
        self.assertEqual(self.client.get(f"{self.path}{self.outside.pk}/income-calendar/").status_code, 403)
        for fields in (("period_month","net_amount"), ("employee_no","net_amount"), ("employee_no","period_month")):
            grant(*fields)
            self.assertNotIn("income_calendar", self.client.get(base).json())
            self.assertEqual(self.client.get(url).status_code, 403)

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 27))
    def test_roster_calendar_requires_both_resources_and_uses_original_payroll_department(self, _today):
        moved = transfer_assignment(employment_id=self.job.pk, effective_on=self.end,
                                    assignment=AssignmentDetails(self.other.pk, "临时调岗", "REGULAR"))
        base = f"/api/hr/employees/{moved.pk}/"
        url = base+"income-calendar/"
        role = create_role(actor=self.root, catalog=self.catalog, code="roster_income", name="档案工资", protected=True)
        def grants(hr_keys, pay_keys, *, pay_scope="CUSTOM", pay_dept=None):
            rules = (GrantRule("hr.employee.action.view", "CUSTOM", (self.other.pk,),
                               tuple(FieldRule("hr.employee.field."+key, "PLAIN") for key in hr_keys)),)
            if pay_keys:
                rules += (GrantRule("hr.payroll.action.view", pay_scope, (pay_dept or self.dept.pk,) if pay_scope=="CUSTOM" else (),
                                    tuple(FieldRule("hr.payroll.field."+key, "PLAIN") for key in pay_keys)),)
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
        identity = ("employee_no", "period_month")
        income = (*identity, "net_amount", "currency_code")
        grants(("employee_id",), income)
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)
        self.assertEqual(self.client.get(base).json()["income_calendar"]["assignment_id"], moved.pk)
        with patch("apps.hr.payroll_api.confirmed_payroll_amount", side_effect=AssertionError("隐藏应发不能解密")):
            response = self.client.get(url, {"period_month":"2026-10"})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertIn("no-store", response["Cache-Control"])
            month = response.json()
            self.assertEqual([(r["id"], r["net_amount"]) for r in month["results"]], [(self.row.pk, "600.00")])
            self.assertEqual(month["totals"], [{"currency_code":"CNY", "net_amount":"600.00"}])
        for query in ("?period_month=2026-13", "?period_month=2026-10&period_month=2026-11", "?employee_id=1"):
            self.assertEqual(self.client.get(url+query).status_code, 400)
        self.assertEqual(self.client.get(f"/api/hr/employees/{self.row.assignment_id}/income-calendar/").status_code, 403)
        for hr_keys, pay_keys in ((("full_name",), income), (("employee_id",), identity), (("employee_id",), ())):
            grants(hr_keys, pay_keys)
            self.assertNotIn("income_calendar", self.client.get(base).json())
            self.assertEqual(self.client.get(url, {"period_month":"2026-10"}).status_code, 403)
        # 当前部门可查看工资但不能读取原部门旧工资；有权查的新员工可以正常查看空月。
        grants(("employee_id",), income, pay_dept=self.other.pk)
        self.assertEqual(self.client.get(url, {"period_month":"2026-10"}).json()["count"], 0)
        pending = hire_employee(full_name="尚未计薪", employee_no="FUTURE-CAL", hired_on=timezone.localdate()+timedelta(days=2),
                                assignment=AssignmentDetails(self.other.pk, "运营", "REGULAR"))
        fresh = f"/api/hr/employees/{pending.assignments.get().pk}/"
        self.assertIn("income_calendar", self.client.get(fresh).json())
        empty = self.client.get(fresh+"income-calendar/").json()
        self.assertEqual((empty["period_month"], empty["results"], empty["totals"]),
                         (timezone.localdate().strftime("%Y-%m"), [], []))
        # 本人范围按当前员工账号绑定判定，同部门花名册读取权不扩大本人工资范围。
        self.job.employee.account = self.reader
        self.job.employee.save(update_fields=["account"])
        grants(("employee_id",), income, pay_scope="SELF")
        self.assertEqual(self.client.get(url, {"period_month":"2026-10"}).json()["count"], 1)
        self.assertNotIn("income_calendar", self.client.get(fresh).json())
        self.assertEqual(self.client.get(f"/api/hr/employees/{self.outside.assignment_id}/income-calendar/").status_code, 403)

    def test_net_replacement_is_per_employment_and_month_is_strict(self):
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        next_batch = self.new_batch(previous=self.batch)
        gross = confirm_payroll_gross(prepare_payroll(batch_id=next_batch.pk, employment_id=self.job.pk,
                                                      attendance_id=self.attendance.pk).pk)
        ids = lambda: {row["id"] for row in self.client.get(self.path).json()["results"]}
        self.assertEqual(ids(), {self.row.pk, self.outside.pk})
        url = f"{self.path}{self.row.pk}/income-calendar/"
        self.assertEqual([row["id"] for row in self.client.get(url).json()["results"]], [self.row.pk])
        replacement = self.confirm_net(gross, self.social)
        self.assertEqual(self.client.get(url).status_code, 403)
        current = self.client.get(f"{self.path}{replacement.pk}/income-calendar/").json()
        self.assertEqual([row["id"] for row in current["results"]], [replacement.pk])
        self.assertEqual(ids(), {replacement.pk, self.outside.pk})
        self.assertEqual(self.client.get(self.path, {"period_month": "2026-11"}).json()["count"], 0)
        self.assertEqual(self.client.get(self.path, {"period_month": "2026-13"}).status_code, 400)
        self.assertEqual(self.client.get(self.path, {"net_amount": "600.00"}).status_code, 400)

    def test_filters_follow_adopted_job_snapshot_and_only_use_visible_identity(self):
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        # 即使旧任职的岗级后来补改，确认时的零级仍应查得到。
        old_job = Assignment.objects.get(pk=self.row.assignment_id)
        old_job.position_grade_level = 6
        old_job.save(update_fields=["position_grade_level", "updated_at"])
        update_employee_profile(employee_id=self.job.employee_id, identity_type_code="CN_ID",
                                identity_number="990000200003010024")
        transfer_assignment(employment_id=self.job.pk, effective_on=self.end, change_reason="转到新部门",
                            assignment=AssignmentDetails(self.other.pk, "经理", Assignment.EmploymentType.REGULAR,
                                                         position_grade_level=8))
        filters = {"period_month":"2026-09", "end_month":"2026-10", "employee_name":"人员", "employee_no":"101",
                   "department_name":"原计薪", "position_name":"运营", "grade_min":"0", "grade_max":"0",
                   "hired_from":"2026-10-01", "hired_to":"2026-10-01", "sex":"F", "page_size":"1"}
        page = self.client.get(self.path, filters)
        self.assertEqual(page.status_code, 200, page.content)
        self.assertEqual(page.json()["count"], 1)
        self.assertEqual(page.json()["results"][0]["id"], self.row.pk)
        for key, value in (("position_name","经理"), ("department_name","其他"), ("grade_max","-1"),
                           ("sex","M"), ("end_month","2026-09"), ("hired_from","2026-10-02")):
            conditions = {**filters, key:value}
            if key == "grade_max": conditions.pop("grade_min")
            if key == "hired_from": conditions.pop("hired_to")
            self.assertEqual(self.client.get(self.path, conditions).json()["count"], 0, key)
        for bad in ({"end_month":"2026-11"}, {"period_month":"2026-11","end_month":"2026-10"},
                    {"hired_to":"2026-02-30"}, {"grade_min":"2","grade_max":"1"}, {"employee_name":"  "}):
            self.assertEqual(self.client.get(self.path,bad).status_code, 400, bad)
        role = create_role(actor=self.root, catalog=self.catalog, code="pay_filter_reader", name="工资查询")
        self.grant(role, self.dept, "MASKED", month=True)
        self.assertEqual(sign_in(self.client, username=self.reader.username).status_code, 200)
        with patch("apps.hr.roster_filters.read_demographics", side_effect=AssertionError("未获证件派生权")):
            allowed = self.client.get(self.path).json()["filter_fields"]
            self.assertEqual(allowed, ["end_month","period_month"])
            for key in ("employee_name","employee_no","department_name","position_name","grade_min","hired_from","sex"):
                self.assertEqual(self.client.get(self.path,{key: filters[key]}).status_code, 403, key)

    def test_historical_grade_intersects_payroll_and_hr_department_scopes(self):
        role = create_role(actor=self.root,catalog=self.catalog,code="grade_reader",name="历史岗级查询")
        grants = (
            GrantRule("hr.payroll.action.view","ALL",fields=(FieldRule("hr.payroll.field.employee_no","PLAIN"),)),
            GrantRule("hr.employee.action.view","CUSTOM",(self.dept.pk,),fields=(
                FieldRule("hr.employee.field.employee_id","PLAIN"), FieldRule("hr.employee.field.position_grade_level","PLAIN"))),
        )
        replace_authorizations(actor=self.root,catalog=self.catalog,role_id=role.pk,grants=grants)
        assign_role(actor=self.root,catalog=self.catalog,role_id=role.pk,user_id=self.reader.pk)
        self.assertEqual(self.client.get(self.path).json()["count"],2)
        filtered = self.client.get(self.path,{"grade_min":"0","grade_max":"0"}).json()
        self.assertEqual(filtered["results"],[{"id": self.row.pk, "employee_no":self.job.employee_no}])
        self.assertEqual(self.client.get(self.path,{"position_name":"运营"}).status_code,403)

    def test_project_filter_uses_each_salary_month_and_returns_full_pay_for_each_matching_brand(self):
        from datetime import timedelta
        from apps.pm.models import Client as BrandClient, Project
        from apps.pm.services.operations import record_project_member
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code,200)
        customer = BrandClient.objects.create(client_code="PAY-P", name="查询客户", code_month=self.month,
            sequence_no=1, create_request_key="pay-filter-client", create_request_fingerprint="f"*64)
        brands = [Project.objects.create(client=customer, department=self.dept, name=f"查询品牌{n}",
            project_code=f"PAY-{n}", sequence_no=n, code_month=self.month, starts_on=self.month-timedelta(days=10),
            create_request_key=f"pay-filter-{n}", create_request_fingerprint="a"*64) for n in range(1,5)]
        def member(project, start, end=None, role="MANAGER"):
            return record_project_member(project_id=project.pk, employee_id=self.job.employee_id,
                                         valid_from=start, valid_to=end, role_code=role)
        member(brands[0],self.month)
        member(brands[0],self.month,role="GENERAL_MANAGER")
        member(brands[1],self.end-timedelta(days=1),self.end)
        member(brands[2],self.end)
        member(brands[3],self.month-timedelta(days=10),self.month)
        for project, count in zip(brands,(1,1,0,0),strict=True):
            resp=self.client.get(self.path,{"project_id":project.pk,"period_month":"2026-09","end_month":"2026-11"})
            self.assertEqual(resp.status_code,200,resp.content)
            page=resp.json()
            self.assertEqual(page["count"],count)
            if count:
                item=page["results"][0]
                self.assertEqual(item["id"],self.row.pk)
                self.assertEqual(item["net_amount"],item["employee_month_net"])
                self.assertEqual((item["gross_amount"], item["employee_month_gross"]), ("650.00", "650.00"))
        self.assertEqual(self.client.get(self.path,{"project_id":"bad"}).status_code,400)
        self.assertEqual(self.client.get(self.path,{"project_id":brands[-1].pk+999}).status_code,403)
        normal=self.client.get(self.path,{"employee_no":self.job.employee_no}).json()
        self.assertNotIn("employee_month_net",normal["results"][0])
        role = create_role(actor=self.root,catalog=self.catalog,code="only_pay",name="工资查询")
        self.grant(role,self.dept,"MASKED",month=True)
        self.assertEqual(sign_in(self.client, username=self.reader.username).status_code,200)
        self.assertNotIn("project_id",self.client.get(self.path).json()["filter_fields"])
        self.assertEqual(self.client.get(self.path,{"project_id":brands[0].pk}).status_code,403)

        # 有项目查询及工资脱敏授权时，只能回读占位符，汇总过程也不解密。
        from apps.core.tests.workbench_role_fixtures import create_operator
        operator=create_operator(admin=self.root,catalog=self.catalog,username="project_pay_mask",password=PASSWORD,
            department=self.dept,department_ids=(self.dept.pk,),menus=("hr.payroll",),
            rights={"hr.payroll":"view","hr.employee":"view","pm.member":"view","pm.project":"view"},
            read_fields={"hr.payroll":{"employee_no","period_month","currency_code"}})
        assign_role(actor=self.root,catalog=self.catalog,role_id=role.pk,user_id=operator.pk)
        sign_in(self.client,username=operator.username)
        with patch("apps.hr.payroll_api.confirmed_net_amount") as decrypt, patch(
            "apps.hr.payroll_month_totals.confirmed_net_amount") as total_decrypt:
            page=self.client.get(self.path,{"project_id":brands[0].pk}).json()
            self.assertEqual(len(page["results"]),1,page["results"])
            self.assertEqual(page["results"][0].get("net_amount"),"***",page["results"])
            self.assertEqual(page["results"][0].get("employee_month_net"),"***",page["results"])
            self.assertNotIn("employee_month_gross", page["results"][0])
            decrypt.assert_not_called()
            total_decrypt.assert_not_called()
        Project.objects.filter(pk=brands[0].pk).update(department=self.other)
        self.assertEqual(self.client.get(self.path,{"project_id":brands[0].pk}).status_code,403)

    def test_grade_backfill_preserves_unknown_when_assignment_changed(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps
        from django.db import connection
        from apps.hr.models import PayrollRecord
        # 模拟升级前两份已确认工资。最近更正过的任职无法证明当初岗级。
        ids = [self.row.pk, self.outside.pk]
        PayrollRecord.objects.filter(pk__in=ids).update(position_grade_level_snapshot=None)
        old_job = Assignment.objects.get(pk=self.row.assignment_id)
        old_job.position_grade_level = 7
        old_job.save(update_fields=["position_grade_level", "updated_at"])
        migrate = import_module("apps.hr.migrations.0015_payroll_grade_snapshot").backfill_known_grades
        migrate(apps, SimpleNamespace(connection=connection))
        self.row.refresh_from_db()
        self.outside.refresh_from_db()
        self.assertIsNone(self.row.position_grade_level_snapshot)
        self.assertEqual(self.outside.position_grade_level_snapshot, 0)

    def test_confirmed_gross_composition_separates_signed_lines_and_respects_field_access(self):
        # 同类经营调整互相抵扣时，两个方向仍须各自可复核。
        adjustments = []
        for source, category, value in (("reward", "REWARD", "25.31"), ("penalty", "PENALTY", "-9.08"),
                                         ("extra", "BUSINESS", "4.22"), ("less", "BUSINESS", "-4.20")):
            item = record_payroll_adjustment(employment_id=self.job.pk, period_month=self.month,
                category_code=category, amount=value, reason="已核对原始金额", source=FeedbackSource("MANUAL", source, "1"))
            adjustments.append(confirm_payroll_adjustment(item.pk).pk)
        batch = self.new_batch(previous=self.batch)
        trial = prepare_payroll(batch_id=batch.pk, employment_id=self.job.pk,
                                attendance_id=self.attendance.pk, adjustment_ids=adjustments)
        row = self.confirm_net(confirm_payroll_gross(trial.pk), self.social)
        url = f"{self.path}{row.pk}/"
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        detail = self.client.get(url).json()
        summary = detail["gross_composition"]
        self.assertEqual((summary["additions"], summary["deductions"], detail["gross_amount"], detail["net_amount"]),
                         ("679.53", "13.28", "666.25", "616.25"))
        self.assertEqual({item["category_code"]: (item["additions"], item["deductions"]) for item in summary["items"]},
                         {"ATTENDANCE": ("650.00", "0.00"), "REWARD": ("25.31", "0.00"),
                          "PENALTY": ("0.00", "9.08"), "BUSINESS": ("4.22", "4.20")})

        role = create_role(actor=self.root, catalog=self.catalog, code="composition_reader", name="工资核对")
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)
        self.assertEqual(sign_in(self.client, username=self.reader.username).status_code, 200)
        for gross, lines in (("MASKED", "PLAIN"), ("PLAIN", "MASKED"), ("HIDDEN", "PLAIN"), ("PLAIN", "HIDDEN")):
            rule = GrantRule("hr.payroll.action.view", "CUSTOM", (self.dept.pk,), (
                FieldRule("hr.payroll.field.gross_amount", gross), FieldRule("hr.payroll.field.payroll_lines", lines)))
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=(rule,))
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("gross_composition", response.json())
        self.assertNotEqual(self.client.get(f"{self.path}{self.outside.pk}/").status_code, 200)

    def test_supplement_keeps_frozen_amount_and_deduplicates_source(self):
        detail_url = f"{self.path}{self.row.pk}/"
        command = detail_url + "supplement/"
        data = {"supplement_month": "2026-11-01", "adjustment_amount": "-10.00",
                "source_record_key": "CORR-101", "reason": "工资补差核对"}
        self.assertEqual(submit(self.client, command, data).status_code, 403)
        role = create_role(actor=self.root, catalog=self.catalog, code="netread", name="实发查询", protected=False)
        self.grant(role, self.dept, "MASKED")
        self.assertEqual(self.client.get(detail_url).json(), {"id": self.row.pk, "net_amount": "***"})
        self.assertEqual(submit(self.client, command, data).status_code, 403)
        # 个人社保可单独授明文；其他被掩码或隐藏的工资字段不能借详情复原。
        masked_gross = FieldRule("hr.payroll.field.gross_amount", "MASKED")
        protected = create_role(actor=self.root, catalog=self.catalog, code="socialreader", name="社保扣款查询")
        social_only = GrantRule("hr.payroll.action.view", "CUSTOM", (self.dept.pk,),
                                (masked_gross, FieldRule("hr.payroll.field.personal_social_amount", "PLAIN")))
        replace_authorizations(actor=self.root,catalog=self.catalog,role_id=protected.pk,grants=(social_only,))
        assign_role(actor=self.root,catalog=self.catalog,role_id=protected.pk,user_id=self.reader.pk)
        with patch("apps.hr.payroll_api.confirmed_payroll_amount", wraps=confirmed_payroll_amount) as load:
            limited = self.client.get(detail_url).json()
        self.assertEqual(limited, {"id":self.row.pk,"net_amount":"***","gross_amount":"***","personal_social_amount":"30.00"})
        self.assertEqual([call.kwargs["field"] for call in load.call_args_list], ["personal_social_amount"])

        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        self.assertEqual(submit(self.client, command, data).status_code, 204)
        self.assertEqual(submit(self.client, command, data).status_code, 204)
        self.assertEqual(submit(self.client, command, {**data, "adjustment_amount": "-11.00"}).status_code, 400)
        detail = self.client.get(detail_url).json()
        self.assertEqual([detail[key] for key in ("gross_amount","personal_social_amount","tax_amount","net_amount")],
                         ["650.00","30.00","20.00","600.00"])
        self.assertTrue(any(line["wage_standard_id"] for line in detail["payroll_lines"]))
        self.assertEqual((detail["gross_composition"]["additions"], detail["gross_composition"]["deductions"]),
                         ("650.00", "0.00"))
        self.assertEqual([(r["status_code"], r["adjustment_amount"]) for r in detail["supplements"]], [("DRAFT", "-10.00")])
