"""验收部门经理办理项目扣罚、旧财务输入兼容、估算的字段可见性与版本并发。"""
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.pm.services.finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
from apps.pm.tests import test_sales_expenses as sales
from apps.pm.tests.health_review_data import seed_confirmed_estimate
from apps.rbac.services.authorization import FieldRule, GrantRule


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ProjectPenaltyTests(TestCase):
    protected_role = True
    post = sales.SalesExpenseTests.post
    rules = sales.SalesExpenseTests.rules
    authorize = sales.SalesExpenseTests.authorize

    def setUp(self):
        sales.SalesExpenseTests.setUp(self)
        self.url = f"/api/pm/projects/{self.project.pk}/penalties/"

    def write(self, value="500", version="0", key="first", **changes):
        data = {"penalty_month": self.month.isoformat()[:7], "penalty_version": version,
                "project_penalty": value, "penalty_reference": "经理对账依据", **changes}
        return self.post(self.url+"register/", data, key=key).status_code

    def test_manager_entry_replaces_legacy_for_estimate_without_changing_financial_facts(self):
        report = self.client.get(self.url).json()
        self.assertIsNone(report["estimate_before_penalty"])
        self.assertIsNone(report["project_penalty"])
        seed_confirmed_estimate(self.project, self.month)
        report = self.client.get(self.url).json()
        self.assertEqual((report["estimate_before_penalty"], report["estimate_after_penalty"]), ("7000.00", None))
        def finance(amount, previous=None):
            row = record_monthly_finance_input(project_id=self.project.pk, period_month=self.month,
                project_penalty=amount, base_cost="120", source_record_key="financial", source_version_key=str(amount),
                correction_reason="核对月度成本" if previous else None, supersedes_id=previous.pk if previous else None)
            return confirm_monthly_finance_input(row.pk)
        first = finance("5")
        report = self.client.get(self.url).json()
        self.assertEqual((report["project_penalty"], report["estimate_after_penalty"]), ("5.00","6995.00"))
        self.assertEqual(self.write(), 400)
        self.assertEqual(self.write(version=report["penalty_version"]), 204)
        self.assertEqual(self.write(version=report["penalty_version"]), 204)
        self.assertEqual(self.write("501", version=report["penalty_version"]), 400)
        finance("99", first)
        updated = self.client.get(self.url).json()
        self.assertEqual((updated["project_penalty"], updated["estimate_after_penalty"]), ("500.00","6500.00"))
        self.assertEqual(self.write("0", updated["penalty_version"], "correction"), 204)
        self.assertEqual(self.client.get(self.url).json()["estimate_after_penalty"], "7000.00")
        self.assertEqual(self.write("100", updated["penalty_version"], "stale"), 400)
        self.assertEqual(self.project.penalty_reports.count(), 2)
        self.assertFalse(self.project.settlement_feedback.exists())
        self.assertEqual(self.project.monthly_finance_inputs.count(), 2)
        self.project.terms_versions.update(settlement_rate="0.06")
        stale = self.client.get(self.url).json()
        self.assertEqual((stale["estimate_before_penalty"], stale["estimate_after_penalty"], stale["review_status"]),
                         (None, None, "ESTIMATE_NEEDS_REVIEW"))

    def test_only_current_manager_may_register_valid_amount(self):
        for value in ("-0.01", "0.001", None, True, "1"*17):
            self.assertEqual(self.write(value), 400)
        self.assertEqual(self.write(penalty_reference=" "), 400)
        self.assertEqual(self.write(penalty_month="2026-13"), 400)
        self.member.role_code = "PROJECT_LEAD"
        self.member.save(update_fields=["role_code"])
        self.assertFalse(self.client.get(self.url).json()["editable"])
        self.assertEqual(self.write(), 403)
        self.assertFalse(self.project.penalty_reports.exists())

    def test_hidden_estimate_cannot_be_inferred_and_original_department_is_required(self):
        self.assertEqual(self.write(), 204)
        fields = ("penalty_month","project_penalty","estimate_after_penalty","penalty_version","status_code")
        self.rules((GrantRule("pm.project.action.view", "DEPT", fields=tuple(
            FieldRule("pm.project.field."+key, "PLAIN") for key in fields)),))
        report = self.client.get(self.url).json()
        self.assertNotIn("estimate_after_penalty", report)
        self.assertNotIn("penalty_reference", report)
        self.assertNotIn("review_status", report)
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
