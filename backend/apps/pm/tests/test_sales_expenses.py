"""用真实工作台会话核对项目销售费用来源、版本和部门经理权限。"""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.pm.models import ProjectMember
from apps.pm.services.finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
from apps.pm.services.month_results import record_month_result
from apps.pm.tests import test_workbench_changes as workbench
from apps.rbac.services.authorization import FieldRule, GrantRule


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SalesExpenseTests(TestCase):
    post = workbench.ProjectActionTests.post
    rules = workbench.ProjectActionTests.rules
    authorize = workbench.ProjectActionTests.authorize

    def setUp(self):
        workbench.ProjectActionTests.setUp(self)
        self.project, _ = workbench.ProjectActionTests.project(self)
        self.authorize("pm.project")
        self.month = self.project.starts_on
        job = hire_employee(full_name="在任部门经理", employee_no="SALES-1", hired_on=self.month,
            assignment=AssignmentDetails(self.dept.pk, "部门经理", Assignment.EmploymentType.REGULAR))
        Employee.objects.filter(pk=job.employee_id).update(account=self.user)
        self.member = ProjectMember.objects.create(project=self.project, employee_id=job.employee_id, role_code="MANAGER",
            valid_from=self.month, status_code="CONFIRMED", confirmed_at=timezone.now())
        self.url = f"/api/pm/projects/{self.project.pk}/sales-expenses/"

    def write(self, amount="10", version=0, key="first", **changes):
        return self.post(self.url+"register/", {"expense_month": self.month.isoformat()[:7], "expense_version": version,
            "sales_expense": amount, "sales_reference": "本月原始单据", **changes}, key=key).status_code

    def test_revision_preserves_other_sources_and_existing_month_result(self):
        original = confirm_monthly_finance_input(record_monthly_finance_input(project_id=self.project.pk,
            period_month=self.month, source_record_key="old", source_version_key="1", base_cost="125",
            expected_collection_on=self.month + timedelta(days=3), expense_rate="0", project_penalty="20",
            sales_expense="7.50", input_note="受限综合成本依据").pk)
        result = record_month_result(project_id=self.project.pk, period_month=self.month,
            project_version_id=self.project.versions.get().pk, finance_input_id=original.pk,
            complete_cost_components=("SALES_COST",), include_sales_expense=False)
        self.assertEqual(result.sales_expense, Decimal("7.50"))
        # 旧财务输入可继续用于月结，经理的首次登记从空值开始。
        self.assertIsNone(self.client.get(self.url).json()["sales_expense"])
        self.assertEqual(self.write("0", 0), 204)
        self.assertEqual(self.write("0", 0), 204)
        self.assertEqual(self.write("1", 0), 400)
        self.assertEqual(self.write("1200.60", 0, "stale"), 400)
        self.assertEqual(self.write("1200.60", 1, "second"), 204)
        current = self.project.monthly_finance_inputs.get()
        self.assertEqual((current.pk, current.sales_expense), (original.pk, Decimal("7.50")))
        for field in ("base_cost","expense_rate","project_penalty","expected_collection_on","input_note"):
            self.assertEqual(getattr(current, field), getattr(original, field))
        result.refresh_from_db()
        self.assertEqual((result.sales_expense, result.finance_input_id), (Decimal("7.50"), original.pk))
        data = self.client.get(self.url, {"page_size":1}).json()
        self.assertEqual((data["sales_expense"], data["count"], data["results"][0]["expense_version"]), ("1200.60", 2, 2))
        self.assertNotIn("受限综合成本依据", str(data))
        self.assertEqual(self.client.get(self.url, {"page_size":1, "page":2}).json()["results"][0]["sales_expense"], "0.00")
        other_month = (self.month + timedelta(days=35)).isoformat()[:7]
        self.assertIsNone(self.client.get(self.url, {"expense_month":other_month}).json()["sales_expense"])

    def test_pending_financial_input_is_independent_and_invalid_entries_leave_no_rows(self):
        for value in ("-0.01", "0.001", "一元", None, True, "1"*17):
            self.assertEqual(self.write(value), 400)
        for month in (None, "bad", "9999-12", "2025-13", "2026-1"):
            self.assertEqual(self.write(expense_month=month), 400)
        self.assertEqual(self.write(sales_reference=" "), 400)
        self.assertFalse(self.project.sales_reports.exists())
        record_monthly_finance_input(project_id=self.project.pk, period_month=self.month,
            source_record_key="pending", source_version_key="1", base_cost="12")
        report = self.client.get(self.url).json()
        self.assertTrue(report["editable"])
        self.assertEqual(self.write(version=0), 204)
        self.assertEqual(self.project.monthly_finance_inputs.get().status_code, "DRAFT")
        self.assertEqual(self.project.sales_reports.count(), 1)

    def test_current_membership_view_fields_and_both_departments_are_checked(self):
        self.member.role_code = "PROJECT_LEAD"
        self.member.save(update_fields=["role_code"])
        self.assertFalse(self.client.get(self.url).json()["editable"])
        self.assertEqual(self.write(), 403)
        self.member.role_code = "MANAGER"
        self.member.save(update_fields=["role_code"])
        self.assertEqual(self.write(), 204)
        def view(*keys):
            return GrantRule("pm.project.action.view", "DEPT", fields=tuple(
                FieldRule("pm.project.field."+key, "PLAIN") for key in keys))
        fields = ("expense_month","sales_expense","sales_reference","expense_version")
        write = GrantRule("pm.project.action.register_sales_expense", "DEPT", fields=tuple(
            FieldRule("pm.project.field."+key, "HIDDEN", True) for key in fields))
        self.rules((view("expense_month","status_code","expense_version"),write))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.write(), 403)
        self.rules((view("expense_month","sales_expense"),))
        report = self.client.get(self.url).json()
        self.assertEqual(report["results"], [{"sales_expense":"10.00"}])
        self.assertFalse(report["editable"])
        self.rules((view(*fields, "status_code"),write))
        # 本月转部门后，即使账号能办新部门项目，也须有权看首版实际登记的原部门。
        original = self.project.versions.get()
        now = timezone.now()
        self.project.versions.update(effective_to_at=now)
        self.project.versions.create(department=self.other, department_name_snapshot=self.other.name, revision_no=2,
            effective_from_at=now, recorded_at=now, project_name_snapshot=self.project.name,
            project_status_code=self.project.status_code)
        self.project.department = self.other
        self.project.save(update_fields=["department"])
        self.user.department = self.other
        self.user.save(update_fields=["department"])
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.write(version=1, key="other"), 403)
        self.authorize("pm.project")
        self.assertEqual(self.write(version=1, key="both"), 204)
        self.assertEqual(set(self.project.sales_reports.values_list("project_version_id", flat=True)), {original.pk})
