"""花名册编辑及转正共用工号变更服务，动作权限与可见范围分别复核。"""

from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.declaration import EMPLOYEE_REQUIRED
from apps.hr.models import Employment, Position
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
from apps.org.models import Department
from apps.rbac.models import Role
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.job_provisioning import sync_job_roles
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class EmployeeNumberApiTests(TestCase):
    base = "/api/hr/employees/"

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("number_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        sync_job_roles(apply=True)
        cls.dept = Department.objects.create(code="OPS", name="运营部")
        cls.pos = Position.objects.create(department=cls.dept, code="HOST", name="主播")
        cls.staff = Department.objects.create(code="HR", name="人事部")

    def setUp(self):
        self.today = timezone.localdate()
        self.hired = self.today - timedelta(days=30)
        self.job = self.hire("试用员工", "PROBATION")
        self.row = self.job.assignments.get()
        self.old = self.job.employee_no

    def hire(self, name, kind):
        return hire_employee(full_name=name, hired_on=self.hired, assignment=AssignmentDetails(
            self.dept.pk, position_id=self.pos.pk, employment_type_code=kind))

    def login(self, code, department=None):
        user = User.objects.create_user("number_operator", PASSWORD, department=department or self.dept,
                                        must_change_password=False)
        assign_role(actor=self.admin, catalog=get_catalog(), user_id=user.pk, role_id=Role.objects.get(code=code).pk)
        self.assertEqual(sign_in(self.client, user.username).status_code, 200)
        return user

    def command(self, action, row=None, **body):
        return submit(self.client, f"{self.base}{(row or self.row).pk}/{action}/", body).status_code

    def hire_form(self, name):
        return {"department_id": self.dept.pk, "position_id": self.pos.pk, "full_name": name,
                "employment_type_code": "INTERN", "hired_on": self.today.isoformat()}

    def test_search_by_complete_number_excludes_other_staff_with_same_initials(self):
        self.login("job_hr")
        first = self.hire("张三", "REGULAR")
        second = self.hire("赵四", "REGULAR")
        self.assertEqual(second.employee_no, first.employee_no + "-02")
        self.assertEqual(self.client.get(self.base, {"search": "jgzs"}).json()["count"], 2)
        rows = self.client.get(self.base, {"search": first.employee_no}).json()["results"]
        self.assertEqual([row["employee_no"] for row in rows], [first.employee_no])

    def test_hr_can_use_a_provided_number_or_leave_it_blank_on_hire(self):
        self.login("job_hr")
        fields = self.client.get(self.base).json()["capabilities"]["create_fields"]
        self.assertIn("employee_no", fields)
        form = dict(self.hire_form("新入职员工"), employee_no=" 00159 ")
        self.assertEqual(submit(self.client, self.base, form).status_code, 204)
        job = Employment.objects.get(employee__full_name=form["full_name"])
        self.assertEqual(job.employee_no, "00159")
        self.assertFalse(job.number_changes.exists())
        blank = dict(self.hire_form("新实习生"), employee_no="   ")
        self.assertEqual(submit(self.client, self.base, blank).status_code, 204)
        generated = Employment.objects.get(employee__full_name=blank["full_name"])
        self.assertTrue(generated.employee_no.strip())
        self.assertEqual(submit(self.client, self.base, dict(blank, employee_no="00159")).status_code, 400)
        self.assertEqual(Employment.objects.count(), 3)

    def test_create_without_number_write_access_may_only_use_automatic_numbering(self):
        catalog = get_catalog()
        role = create_role(actor=self.admin, catalog=catalog, code="hire_limited", name="入职受限")
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=(
            GrantRule("hr.department.action.view", "DEPT"),
            GrantRule("hr.position.action.view", "DEPT"),
            GrantRule("hr.employee.action.create", "DEPT", fields=tuple(
                FieldRule("hr.employee.field." + key, can_write=True) for key in EMPLOYEE_REQUIRED)),
        ))
        self.login(role.code)
        form = self.hire_form("自动编号员工")
        self.assertEqual(submit(self.client, self.base, dict(form, employee_no="00159")).status_code, 403)
        self.assertEqual(submit(self.client, self.base, form).status_code, 204)
        self.assertTrue(Employment.objects.get(employee__full_name=form["full_name"]).employee_no)

    def test_department_hr_regularizes_and_replaces_number_in_one_transaction(self):
        actor = self.login("job_hr")
        fields = self.client.get(self.base).json()["results"][0]["action_fields"]
        for action in ("edit", "regularize"):
            self.assertIn("employee_no", fields[action])
        self.assertEqual(self.command("regularize", employee_no=" 00126 ", effective_on=self.today.isoformat()), 204)
        self.job.refresh_from_db()
        self.assertEqual((self.job.regularized_on, self.job.employee_no), (self.today, "00126"))
        self.assertEqual(self.job.assignments.latest("valid_from").employment_type_code, "REGULAR")
        change = self.job.number_changes.get()
        self.assertEqual((change.previous_no, change.new_no, change.created_by_id), (self.old, "00126", actor.pk))
        self.assertEqual(self.client.get(self.base).json()["results"][0]["employee_no"], "00126")

    def test_full_hr_can_edit_after_regularization_or_during_any_active_employment(self):
        self.login("job_full_hr", self.staff)
        self.assertEqual(self.command("regularize", effective_on=self.today.isoformat()), 204)
        self.job.refresh_from_db()
        self.assertEqual(self.job.employee_no, self.old)
        self.assertFalse(self.job.number_changes.exists())
        for i, job in enumerate((self.job, self.hire("实习员工", "INTERN"), self.hire("兼职员工", "PART_TIME"),
                                 self.hire("试用同事", "PROBATION"))):
            row = job.assignments.latest("valid_from")
            number = f"000{i}"
            self.assertEqual(self.command("edit", row, employee_no=number), 204)
            self.assertEqual(self.command("edit", row, employee_no=" ", job_title="主播"), 204)
            job.refresh_from_db()
            self.assertEqual(job.employee_no, number)
            self.assertEqual(job.number_changes.count(), 1)

    def test_invalid_number_profile_or_effective_date_rolls_back_the_whole_command(self):
        self.login("job_hr")
        other = self.hire("其他员工", "REGULAR")
        for number in (other.employee_no, "x" * 129, 123, "A\nB"):
            self.assertEqual(self.command("regularize", effective_on=self.today.isoformat(), employee_no=number), 400)
        self.assertEqual(self.command("edit", full_name=" ", employee_no="00201"), 400)
        self.assertEqual(self.command("regularize", effective_on=self.hired.isoformat(), employee_no="00201"), 400)
        self.job.refresh_from_db()
        self.assertEqual(self.job.employee_no, self.old)
        self.assertIsNone(self.job.regularized_on)
        self.assertEqual(self.job.assignments.count(), 1)
        self.assertFalse(self.job.number_changes.exists())
        self.assertEqual(self.command("regularize", effective_on=self.today.isoformat(), employee_no=""), 204)
        self.job.refresh_from_db()
        self.assertEqual(self.job.employee_no, self.old)

    def test_left_employee_profile_remains_editable_but_number_is_locked(self):
        self.login("job_hr")
        leave_employment(employment_id=self.job.pk, left_on=self.today - timedelta(days=1))
        row = self.client.get(self.base, {"employment_state": "left"}).json()["results"][0]
        self.assertNotIn("employee_no", row["action_fields"]["edit"])
        self.assertEqual(self.command("edit", employee_no="00202"), 403)
        self.assertEqual(self.command("edit", full_name="补录姓名"), 204)
        self.job.refresh_from_db()
        self.assertEqual(self.job.employee_no, self.old)

    def test_number_requires_plain_view_and_the_corresponding_action_write_grant(self):
        catalog = get_catalog()
        role = create_role(actor=self.admin, catalog=catalog, code="number_limited", name="人事受限")
        self.login(role.code)
        for state, writable in (("MASKED", True), ("PLAIN", False)):
            view_fields = tuple(FieldRule("hr.employee.field." + key, "PLAIN")
                                for key in ("full_name", "left_on", "employment_type_code"))
            view_fields += (FieldRule("hr.employee.field.employee_no", state),)
            grants = [GrantRule("hr.employee.action.view", "DEPT", fields=view_fields)]
            for action, key in (("edit", "full_name"), ("regularize", "effective_on")):
                grants.append(GrantRule("hr.employee.action." + action, "DEPT", fields=(
                    FieldRule("hr.employee.field." + key, can_write=True),
                    FieldRule("hr.employee.field.employee_no", can_write=writable),
                )))
            replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=tuple(grants))
            fields = self.client.get(self.base).json()["results"][0]["action_fields"]
            for action in ("edit", "regularize"):
                self.assertNotIn("employee_no", fields[action])
            self.assertEqual(self.command("edit", employee_no="00203"), 403)
            self.assertEqual(self.command("regularize", effective_on=self.today.isoformat(), employee_no="00203"), 403)
        self.assertEqual(self.command("regularize", effective_on=self.today.isoformat()), 204)
        self.job.refresh_from_db()
        self.assertEqual(self.job.employee_no, self.old)
