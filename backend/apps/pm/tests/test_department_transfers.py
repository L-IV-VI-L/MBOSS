"""用正式会话验证转部门审批边界、跨日生效和已确认原单的部门。"""

from datetime import timedelta
from unittest.mock import patch
from django.test import Client as HttpClient, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.income import record_income
from apps.org.models import Department
from apps.pm.models import MonthlyMetric, Project, ProjectDepartmentTransfer, ScheduleRelease
from apps.pm.services.department_transfers import apply_project_due
from apps.pm.services.finance_inputs import confirm_settlement_feedback
from apps.pm.services.operations import _project_version_at
from apps.pm.services.project_lifecycle import revise_project
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .department_transfer_data import seed_transfer_browser


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class TransferTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("transfer_admin", PASSWORD, must_change_password=False)
        cat = get_catalog()
        synchronize_catalog(cat, publish_workbench=True, enable_workbench=True)
        cls.creds = seed_transfer_browser(cls.admin, cat)
        cls.project = Project.objects.get(project_code="TRANSFER-P")
        cls.target = Department.objects.get(code="TRANSFER-B")

    def setUp(self):
        self.today = timezone.localdate()
        self.base = f"/api/pm/projects/{self.project.pk}/department-transfers/"
        self.users = {}
        for key in ("manager", "reviewer", "one_side"):
            client = HttpClient()
            self.assertEqual(
                sign_in(client, "transfer_" + key, self.creds["MBOSS_E2E_TRANSFER_" + key.upper()]).status_code,
                200,
            )
            self.users[key] = client

    def post(self, user, action, data, key="transfer"):
        return self.users[user].post(
            self.base + action + "/", data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key
        )

    def form(self, when=None, rev=1):
        return {
            "expected_revision_no": rev,
            "target_department_id": self.target.pk,
            "transfer_effective_on": str(when or self.today),
            "transfer_reason": "按业务分工转入新部门",
        }

    def propose(self, when=None, rev=1):
        res = self.post("manager", "propose_transfer", self.form(when, rev))
        self.assertEqual(res.status_code, 204, res.content)
        return ProjectDepartmentTransfer.objects.latest("pk")

    def test_only_project_manager_proposes_and_reviewer_controls_both_departments(self):
        self.assertEqual(self.post("reviewer", "propose_transfer", self.form()).status_code, 403)
        item = self.propose()
        self.assertEqual(self.post("manager", "propose_transfer", self.form()).status_code, 204)
        self.assertEqual(
            self.post("manager", "propose_transfer", self.form(), key="duplicate").status_code, 400
        )
        data = {"transfer_id": item.pk}
        for actor in ("manager", "one_side"):
            self.assertEqual(self.users[actor].get(self.base).json()["actions"], [])
            self.assertEqual(self.post(actor, "approve_transfer", data).status_code, 403)
        self.assertEqual(self.project.department_transfers.count(), 1)
        self.assertEqual(
            set(self.users["reviewer"].get(self.base).json()["actions"]),
            {"approve_transfer", "reject_transfer"},
        )
        self.assertEqual(
            self.post("reviewer", "reject_transfer", data | {"transfer_review_note": " "}).status_code, 400
        )
        self.assertEqual(
            self.post(
                "reviewer", "reject_transfer", data | {"transfer_review_note": "请核对转入部门"}
            ).status_code,
            204,
        )
        self.project.refresh_from_db()
        self.assertNotEqual(self.project.department_id, self.target.pk)
        self.assertEqual(self.post("manager", "propose_transfer", self.form(), key="new").status_code, 204)

    def test_retroactive_transfer_preserves_facts_and_later_project_attributes(self):
        old = self.project.versions.get()
        latest = revise_project(
            project_id=self.project.pk,
            expected_revision_no=1,
            effective_at=timezone.now() - timedelta(days=2),
            health_code="YELLOW",
            change_reason="核对经营数据",
        )
        past = self.today - timedelta(days=4)
        charge = record_income(
            self.project.pk,
            "历史结算",
            {
                "business_period_month": str(self.today.replace(day=1)),
                "settlement_period_month": str(self.today.replace(day=1)),
                "settled_at": timezone.now().isoformat(),
                "recognized_income_amount": "18.00",
                "source_reference": "项目转部门样例",
            },
            actor_id=self.admin.pk,
        )
        charge = confirm_settlement_feedback(charge.pk, actor_id=self.admin.pk)
        release = ScheduleRelease.objects.create(
            project=self.project,
            release_code="original-release",
            revision_no=1,
            date_from=self.today,
            date_to=self.today,
            status_code="PUBLISHED",
            published_at=timezone.now(),
        )
        metric = MonthlyMetric.objects.create(
            project=self.project,
            project_version=latest,
            period_month=self.today.replace(day=1),
            source_system_code="MANUAL",
            source_record_key="transfer-metric",
            source_version_key="1",
            input_manifest={},
            input_manifest_digest="m" * 64,
            live_duration_seconds=0,
            total_gmv="100",
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        item = self.propose(past, 2)
        for _ in range(2):
            reply = self.post("reviewer", "approve_transfer", {"transfer_id": item.pk})
            self.assertEqual(reply.status_code, 204, reply.content)
        item.refresh_from_db()
        self.project.refresh_from_db()
        release.refresh_from_db()
        charge.refresh_from_db()
        self.assertEqual(self.project.department_id, self.target.pk)
        self.assertEqual(
            (charge.confirmed_department_id, release.published_department_id),
            (old.department_id, old.department_id),
        )
        latest.refresh_from_db()
        self.assertEqual(latest.department_id, old.department_id)
        self.assertTrue(latest.superseded_for_attribution)
        self.assertEqual(
            _project_version_at(self.project.pk, timezone.now() - timedelta(days=6)).department_id,
            old.department_id,
        )
        self.assertEqual(
            _project_version_at(self.project.pk, timezone.now() - timedelta(days=3)).department_id,
            self.target.pk,
        )
        now = _project_version_at(self.project.pk, timezone.now())
        self.assertEqual((now.department_id, now.health_code), (self.target.pk, "YELLOW"))
        self.assertEqual(item.status_code, "APPLIED")
        # 分别从三个正式台账核对，旧部门可见原单，转入部门不会因项目移入而获得原单。
        for index, dept in enumerate((old.department, self.target)):
            rights = {
                "finance.income": "view",
                "pm.schedule_release": "view",
                "pm.month_metric": "view",
                "finance.project_income": "view",
                "pm.project": "view",
            }
            user = create_operator(
                admin=self.admin,
                catalog=get_catalog(),
                username=f"transfer_sources_{index}",
                password=PASSWORD,
                department=dept,
                department_ids=(dept.pk,),
                menus=tuple(rights),
                rights=rights,
            )
            client = HttpClient()
            self.assertEqual(sign_in(client, user.username, PASSWORD).status_code, 200)
            for resource, original in (
                ("finance/income", charge),
                ("pm/schedule-releases", release),
                ("pm/monthly-metrics", metric),
            ):
                reply = client.get(f"/api/{resource}/")
                self.assertEqual(reply.status_code, 200, reply.content)
                ids = [row["id"] for row in reply.json()["results"]]
                self.assertEqual(original.pk in ids, index == 0, resource)
            if index == 1:
                report = client.get(
                    "/api/finance/project-income/", {"period_month": self.today.strftime("%Y-%m")}
                )
                self.assertEqual(report.status_code, 200, report.content)
                result = next(row for row in report.json()["results"] if row["id"] == self.project.pk)
                self.assertNotIn("recognized_income", result)

    def test_future_approved_only_applies_on_designated_beijing_day(self):
        tomorrow = self.today + timedelta(days=1)
        item = self.propose(tomorrow)
        self.assertEqual(self.post("reviewer", "approve_transfer", {"transfer_id": item.pk}).status_code, 204)
        item.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual(item.status_code, "APPROVED")
        self.assertNotEqual(self.project.department_id, self.target.pk)
        future = timezone.now() + timedelta(days=1)
        with patch("apps.pm.services.department_transfers.timezone", wraps=timezone) as clock:
            clock.now.return_value = future
            self.assertEqual(self.users["reviewer"].get(self.base).status_code, 200)
            apply_project_due(self.project.pk, future)
        self.project.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual((self.project.department_id, item.status_code), (self.target.pk, "APPLIED"))
        self.assertEqual(self.project.current_revision_no, 2)
        self.assertEqual(timezone.localdate(item.applied_version.effective_from_at), tomorrow)

    def test_expired_manager_and_inactive_target_are_checked(self):
        self.project.members.update(valid_to=self.today)
        self.assertEqual(self.post("manager", "propose_transfer", self.form()).status_code, 403)
        self.project.members.update(valid_to=None)
        item = self.propose()
        Department.objects.filter(pk=self.target.pk).update(is_active=False)
        self.assertIn(
            self.post("reviewer", "approve_transfer", {"transfer_id": item.pk}).status_code, (400, 403)
        )
        item.refresh_from_db()
        self.assertEqual(item.status_code, "PENDING")
