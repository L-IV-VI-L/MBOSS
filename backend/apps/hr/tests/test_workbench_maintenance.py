"""正式工作台的人事资料维护、按生效日期操作和引用保护。"""
from base64 import b64encode
from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.models import Assignment, Employment, Position
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WorkbenchMaintenanceTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_superuser("hr-maintain", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.actor.username).status_code, 200)
        self.dept = Department.objects.create(code="TDEP", name="测试部门")
        self.pos = Position.objects.create(department=self.dept, code="TPOS", name="测试岗位")

    def command(self, resource, pk, action, data=None):
        return submit(self.client, f"/api/hr/{resource}/{pk}/{action}/", data or {}).status_code

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()},
                       MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
    def test_roster_profile_create_read_patch_and_rollback(self):
        """验证正式接口、各表字段、缺省保留以及敏感信息的读取边界。"""
        from apps.hr.models import EmployeePrivate

        day = timezone.localdate()
        base = {"full_name":"花名册联验", "department_id":self.dept.pk, "position_id":self.pos.pk,
                "hired_on":day.isoformat(), "employment_type_code":"PROBATION"}
        extras = {"job_title":"执行负责人", "grade_code":"P3", "position_grade_level":3, "probation_months":2,
                  "probation_ends_on":(day+timedelta(days=58)).isoformat(), "mobile":"90000000001",
                  "emergency_contact_name":"样例联系人", "emergency_contact_phone":"90000000002", "home_address":"样例住址",
                  "identity_type_code":"OTHER", "identity_number":"SAMPLE-1001"}
        url = "/api/hr/employees/"
        self.assertEqual(submit(self.client, url, {**base, **extras}).status_code, 204)
        row = Assignment.objects.get()
        path = f"{url}{row.pk}/"
        self.assertEqual(row.position_grade_level, 3)
        self.assertEqual(row.employment.probation_months, 2)
        private = EmployeePrivate.objects.get()
        self.assertNotIn(b"90000000001", bytes(private.contact_ciphertext))
        self.assertNotIn(b"SAMPLE-1001", bytes(private.identity_ciphertext))
        summary = self.client.get(url).json()["results"][0]
        self.assertNotIn("mobile", summary)
        detail = self.client.get(path).json()
        for field in extras.keys() - {"identity_number"}:
            self.assertEqual(detail[field], extras[field])
        self.assertNotIn("identity_number", detail)
        self.assertEqual(self.command("employees", row.pk, "edit", {"home_address":None,"job_title":"新职务"}), 204)
        self.assertEqual(self.command("employees", row.pk, "edit", {"mobile":"bad","job_title":"应回滚"}), 400)
        self.assertEqual(self.command("employees", row.pk, "edit", {"manager_employee_id":row.employment.employee_id}), 400)
        detail = self.client.get(path).json()
        self.assertEqual((detail["home_address"],detail["mobile"],detail["job_title"]), (None,"90000000001","新职务"))
        self.assertEqual(submit(self.client, url, {**base, **extras}).status_code, 400)
        self.assertEqual(Employment.objects.count(), 1)
        self.assertEqual(submit(self.client, url, {**base, "manager_employee_id":row.employment.employee_id}).status_code, 204)
        self.assertEqual(Assignment.objects.exclude(pk=row.pk).get().manager_employee_id, row.employment.employee_id)

        reader = User.objects.create_user("roster_fields_reader", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor, catalog=catalog, code="roster_fields", name="任职信息阅读")
        grants = (GrantRule("hr.employee.action.view","ALL", fields=(FieldRule("hr.employee.field.job_title","PLAIN"),)),)
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        limited = self.client.get(path).json()
        self.assertEqual(limited["job_title"],"新职务")
        self.assertNotIn("mobile", limited)
        self.assertNotIn("identity_type_code", limited)
        self.assertEqual(self.command("employees", row.pk, "edit", {"mobile":"90000000003"}), 403)

    def test_catalog_mutations_keep_used_records_and_reject_cycles(self):
        self.assertEqual(self.command("departments", self.dept.pk, "edit", {"name":"修改部门"}), 204)
        self.assertEqual(self.command("departments", self.dept.pk, "delete"), 400)
        self.assertEqual(self.command("departments", self.dept.pk, "reparent", {"parent_id":self.dept.pk}), 400)
        self.assertEqual(self.command("positions", self.pos.pk, "edit", {"name":"修改岗位"}), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "disable"), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "enable"), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "delete"), 204)
        self.assertEqual(self.command("departments", self.dept.pk, "delete"), 204)

    def test_roster_lifecycle_does_not_overwrite_previous_assignment(self):
        today = timezone.localdate()
        hired = today - timedelta(days=50)
        job = hire_employee(full_name="测试姓名", hired_on=hired,
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="PROBATION"))
        row = job.assignments.get()
        self.assertEqual(self.command("positions", self.pos.pk, "delete"), 400)
        self.assertEqual(self.command("employees", row.pk, "edit", {"full_name":"更正姓名"}), 204)
        self.assertEqual(self.command("employees", row.pk, "regularize", {"effective_on":(hired+timedelta(days=10)).isoformat()}), 204)
        new_pos = Position.objects.create(department=self.dept, code="NEW", name="新岗位")
        active = job.assignments.get(valid_to__isnull=True)
        change = {"effective_on":(hired+timedelta(days=20)).isoformat(), "position_id":new_pos.pk, "department_id":self.dept.pk}
        self.assertEqual(self.command("employees", active.pk, "transfer", change), 204)
        last = job.assignments.get(valid_to__isnull=True)
        self.assertEqual(self.command("employees", last.pk, "leave", {"left_on":(today-timedelta(days=2)).isoformat()}), 204)
        self.assertEqual(self.client.get("/api/hr/employees/").json()["count"], 0)
        left = self.client.get("/api/hr/employees/", {"employment_state":"left"}).json()["results"]
        self.assertEqual([item["id"] for item in left], [last.pk])
        self.assertEqual(self.command("employees", last.pk, "rehire", {"hired_on":today.isoformat(),
                         "department_id":self.dept.pk,"position_id":self.pos.pk,"employment_type_code":"REGULAR"}), 204)
        self.assertEqual(self.client.get("/api/hr/employees/").json()["count"], 1)
        self.assertEqual(Employment.objects.filter(employee_id=job.employee_id).count(), 2)
        self.assertEqual(Assignment.objects.filter(employment=job).count(), 3)

    def test_transfer_requires_authorization_for_both_departments(self):
        target = Department.objects.create(code="OTHER", name="其他部门")
        post = Position.objects.create(code="OTHERPOS", name="目标岗位", department=target)
        today = timezone.localdate()
        job = hire_employee(full_name="测试调岗", hired_on=today - timedelta(days=5),
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR"))
        catalog = get_catalog()
        reader = User.objects.create_user("limited_hr_staff", PASSWORD, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="limited_hr", name="单部门人事")
        grants = (
            GrantRule("hr.department.action.view", "ALL"), GrantRule("hr.position.action.view", "ALL"),
            GrantRule("hr.employee.action.view", "CUSTOM", (self.dept.pk,), (FieldRule("hr.employee.field.left_on", "PLAIN"),)),
            GrantRule("hr.employee.action.transfer", "CUSTOM", (self.dept.pk,), tuple(
                FieldRule(f"hr.employee.field.{key}", "HIDDEN", True) for key in ("department_id", "position_id", "effective_on")
            )),
        )
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        row = job.assignments.get()
        self.assertEqual(self.command("employees", row.pk, "transfer", {
            "department_id": target.pk, "position_id": post.pk, "effective_on": today.isoformat(),
        }), 403)
        row.refresh_from_db()
        self.assertIsNone(row.valid_to)
