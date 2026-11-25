"""从工作台经办入口实测工资与两个项目月成本，核对本人范围、金额字段及撤权。"""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.tests.processing_fixtures import MONTH, create_employee, create_projects
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, transfer_assignment
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog




@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProcessingWorkbenchTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("processing_root", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.root.username).status_code, 200)
        self.dept = Department.objects.create(name="经营部", code="P1")
        self.other = Department.objects.create(name="其他部", code="P2")
        self.user = User.objects.create_user("processing_reader", PASSWORD, department=self.dept, must_change_password=False)
        self.job, self.assignment, self.social = create_employee("A", self.dept)

    def post(self, url, data=None, expected=204):
        response = submit(self.client, url, data or {})
        self.assertEqual(response.status_code, expected, response.content)
        return response

    def rows(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def test_payroll_uses_confirmed_attendance_from_workbench(self):
        """应出勤先登记，待实际数确认后按 18/20 折算，工资保存采用版本。"""
        _, assignment, _ = create_employee("ATTEND-B", self.dept, with_attendance=False)
        attendance = "/api/hr/attendance-months/"
        runs = "/api/hr/payroll-runs/"
        run_fields = {"period_month": MONTH.isoformat(), "assignment_id": assignment.pk}
        self.post(attendance, {**run_fields, "required_units": "20", "unit_code": "DAY",
                              "source_reference": "B 员工月度应出勤表"})
        first, = [r for r in self.rows(attendance) if r["source_reference"] == "B 员工月度应出勤表"]
        self.post(runs, run_fields, expected=400)
        self.post(f"{attendance}{first['id']}/revise/", {
            "required_units": "20", "credited_units": "18", "unit_code": "DAY",
            "source_reference": "B 员工核签实到表", "adjustment_reason": "月末补入实到天数",
        })
        second, = [r for r in self.rows(attendance) if r["supersedes_id"] == first["id"]]
        self.post(f"{attendance}{second['id']}/confirm/")
        self.post(runs, run_fields)
        calculated, = self.rows(runs)
        self.assertEqual(calculated["attendance_id"], second["id"])
        self.assertEqual(calculated["gross_amount"], "900.00")

    def payroll(self, job, assignment, social):
        url = "/api/hr/payroll-runs/"
        args = {"assignment_id":assignment.pk, "period_month":MONTH.isoformat()}
        self.post(url, args)
        self.post(url, args)
        row, = [row for row in self.rows(url) if row["assignment_id"] == assignment.pk]
        self.assertEqual(row["gross_amount"], "1000.00")
        self.assertIsNotNone(row["attendance_id"])
        self.assertIn("v1", row["wage_sources"])
        detail = f"{url}{row['id']}/"
        self.post(detail + "confirm_gross/")
        self.post(detail + "register_tax/", {"source_record_key":f"TAX-{job.pk}", "tax_amount":"20"})
        row = next(r for r in self.rows(url) if r["id"] == row["id"])
        args = {"social_input_id":social.pk, "tax_input_id":row["tax_input_id"]}
        self.post(detail + "confirm_net/", args)
        self.post(detail + "confirm_net/", args)
        net = next(r for r in self.rows("/api/hr/payroll/") if r["id"] == row["id"])
        self.assertEqual(net["net_amount"], "880.00")
        return row["id"]

    def role(self, name, rules, protected=False):
        role = create_role(actor=self.root, catalog=self.catalog, code=name, name=name, protected=protected)
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.user.pk)
        return role

    def test_adopted_social_bill_requires_pay_and_source_access(self):
        result_id = self.payroll(self.job, self.assignment, self.social)
        url = f"/api/hr/payroll/{result_id}/"
        def salary_rule(state, number="PLAIN"):
            return GrantRule("hr.payroll.action.view", "DEPT", fields=(
                FieldRule("hr.payroll.field.personal_social_amount", state),
                FieldRule("hr.payroll.field.employee_no", number),
                FieldRule("hr.payroll.field.period_month", "PLAIN")))
        roster = GrantRule("hr.employee.action.view", "DEPT", fields=(
            FieldRule("hr.employee.field.employee_id","PLAIN"),))
        social = GrantRule("hr.social_bill.action.view", "DEPT", fields=(
            FieldRule("hr.social_bill.field.bill", "PLAIN"),))
        role = self.role("social-source-reader", (salary_rule("PLAIN"), roster, social), protected=True)
        sign_in(self.client, self.user.username)
        def read():
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()
        # 旧来源只有合计，没有基数和险种金额；不得把缺项补为零。
        source = read()["adopted_social_bill"]
        self.assertEqual((source["id"],source["personal"],source["employer"],source["items"],source["contribution_base"]),
                         (self.social.pk,"100.00","200.00",[],None))
        for rules in ((salary_rule("MASKED"), roster, social), (salary_rule("PLAIN"), roster),
                      (salary_rule("PLAIN"), social), (salary_rule("PLAIN","MASKED"), roster, social),
                      (salary_rule("PLAIN"),GrantRule("hr.employee.action.view","DEPT"),social)):
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
            with patch("apps.hr.services.social_entry.get_social_input_amounts") as decrypt:
                self.assertNotIn("adopted_social_bill",read())
                decrypt.assert_not_called()
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk,
                               grants=(salary_rule("PLAIN"), roster, social))
        # 工资归属和当前任职都仍可见，但本月中途转往另一部门。
        for day, department in ((date(2026,11,5),self.other),(date(2026,11,10),self.dept)):
            transfer_assignment(employment_id=self.job.pk,effective_on=day,
                                assignment=AssignmentDetails(department.pk,"运营","REGULAR"))
        detail = read()
        self.assertEqual(detail["personal_social_amount"],"100.00")
        self.assertNotIn("adopted_social_bill",detail)

    def test_30_70_workbench_pipeline_and_department_projection(self):
        projects = create_projects(self.job, self.dept, self.other)
        payroll = self.payroll(self.job, self.assignment, self.social)
        costs, shares = "/api/hr/employee-costs/", "/api/pm/labor-shares/"
        self.post(costs, {"payroll_record_ids":[payroll], "social_input_id":self.social.pk})
        cost, = self.rows(costs)
        self.assertEqual(Decimal(cost["cost_amount"]), Decimal("1200"))
        self.post(f"{costs}{cost['id']}/confirm_cost/")
        for _ in range(2):
            self.post(shares, {"cost_id":cost["id"]})
        rows = self.rows(shares)
        self.assertEqual([(r["project_id"], Decimal(r["allocated_amount"])) for r in rows],
                         [(projects[0].pk, Decimal("360")), (projects[1].pk, Decimal("840"))])
        self.assertTrue(all(r["payroll_versions"] == f"#{payroll} v1" and
                            r["social_versions"] == f"#{self.social.pk} v1" for r in rows))
        create_fields = (FieldRule("pm.labor_share.field.cost_id", "HIDDEN", True),)
        self.role("project-reader", (
            GrantRule("pm.labor_share.action.view", "DEPT", fields=(FieldRule("pm.labor_share.field.allocated_amount", "MASKED"),)),
            GrantRule("pm.labor_share.action.create", "DEPT", fields=create_fields),
            GrantRule("pm.project.action.view", "ALL"), GrantRule("hr.employee_cost.action.view", "ALL"),
        ), protected=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.assertEqual(self.rows(shares), [{"id":rows[0]["id"], "allocated_amount":"***"}])
        self.post(shares, {"cost_id":cost["id"]}, 403)
        self.assertEqual(self.client.get(costs).json()["results"], [{"id":cost["id"], "actions":[], "action_fields":{}}])

        # 新增确认的工作日改变两项目的分母；原份额仅可作为冻结历史。
        from datetime import datetime, timedelta
        from apps.hr.tests.processing_fixtures import ZONE
        from apps.pm.models import ProjectMember
        from apps.pm.services.operations import confirm_live_participant, confirm_live_session, record_live_participant, record_live_session
        sign_in(self.client, self.root.username)
        member = ProjectMember.objects.get(project=projects[0],employee=self.job.employee)
        start = datetime(2026,11,13,8,tzinfo=ZONE)
        end = start + timedelta(hours=10)
        session = confirm_live_session(record_live_session(project_room_id=member.project_room_id,session_key="ADDED-DAY",
            actual_start_at=start,actual_end_at=end,business_date=start.date()).pk)
        confirm_live_participant(record_live_participant(session_id=session.pk,member_id=member.pk,
            employee_id=self.job.employee_id,role_code="HOST",joined_at=start,left_at=end).pk)
        self.assertTrue(all(r["needs_review"] for r in self.rows(shares)))
        self.post(shares,{"cost_id":cost["id"],"prior_batch_id":rows[0]["allocation_batch_id"],"change_reason":"补入确认实播"})
        revised = self.rows(shares)
        self.assertEqual([Decimal(r["allocated_amount"]) for r in revised],[Decimal("436.36"),Decimal("763.64")])
        self.assertTrue(all(r["revision_no"] == 2 and not r["needs_review"] for r in revised))

    def test_salary_self_binding_same_department_revocation_and_no_cross_binding(self):
        a = self.payroll(self.job, self.assignment, self.social)
        for key, dept in [("B", self.dept), ("C", self.other)]:
            self.payroll(*create_employee(key, dept))
        target = f"/api/hr/employees/{self.assignment.pk}/"
        self.post(target + "bind_account/", {"account_id":self.user.pk})
        another = Assignment.objects.exclude(pk=self.assignment.pk).first()
        self.post(f"/api/hr/employees/{another.pk}/bind_account/", {"account_id":self.user.pk}, 400)
        rule = GrantRule("hr.payroll.action.view", "SELF", fields=(FieldRule("hr.payroll.field.net_amount", "PLAIN"),))
        role = self.role("self-read", (rule,), protected=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.assertEqual(self.rows("/api/hr/payroll/"), [{"id":a, "net_amount":"880.00"}])
        self.assertEqual(self.client.get("/api/hr/payroll-runs/").status_code, 403)
        self.post(target + "bind_account/", {"account_id":self.root.pk}, 403)
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.user.pk, remove=True)
        self.assertEqual(self.client.get("/api/hr/payroll/").status_code, 403)

    def test_wage_revision_preserves_confirmed_result_until_replacement(self):
        first = self.payroll(self.job, self.assignment, self.social)
        url = "/api/hr/payroll-runs/"
        self.post(f"{url}{first}/revise/", {"change_reason":"复核出勤以后另存版本"})
        self.post(f"{url}{first}/revise/", {"change_reason":"复核出勤以后另存版本"})
        self.assertEqual([r["batch_revision"] for r in self.rows(url)], [1, 2])
        self.assertEqual([r["id"] for r in self.rows("/api/hr/payroll/")], [first])
