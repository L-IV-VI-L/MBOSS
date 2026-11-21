"""验证正式核对、办理、更正、范围和金额字段授权。"""

from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.pm.services.metrics import confirm_performance_attribution, record_performance_attribution
from apps.pm.services.operations import record_project_member
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MonthlyRoiApiTests(MonthlyRoiFixtures, TestCase):
    def setUp(self):
        self.catalog = get_catalog()
        self.admin = User.objects.create_superuser("roiaudit", PASSWORD, must_change_password=False)
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, username=self.admin.username)
        self.path = f"/api/hr/monthly-roi/{self.room_member.pk}/"
        self.params = {"period_month": "2026-11", "employment_id": self.host.pk, "member_plan_id": self.binding.pk}

    def test_choices_missing_data_and_foreign_ids(self):
        response = self.client.get(self.path, {"period_month": "2026-11"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["id"] for r in response.json()["choices"]["plans"]], [self.binding.pk])
        self.assertEqual(self.client.get(self.path, self.params | {"employment_id": self.manager.pk}).status_code, 400)
        pending = self.client.get(self.path, self.params).json()
        self.assertEqual((pending["status"], pending["roi"]), ("INCOMPLETE", None))
        self.assertEqual(pending["evidence"]["issues"][0]["participant_id"], self.participant.pk)
        self.assertNotIn("actions", pending)
        self.assertEqual(submit(self.client, self.path + "confirm/", self.params | {"version": pending["version"]}).status_code, 400)
        self.assertFalse(PerformanceInput.objects.exists())

    def test_confirmation_retries_stale_version_and_correction(self):
        self.segment(1, "6000", "2000")
        before = self.client.get(self.path, self.params).json()
        second = self.segment(2, "12000", "6000")
        self.assertEqual(submit(self.client, self.path + "confirm/", self.params | {"version": before["version"]}).status_code, 400)
        review = self.client.get(self.path, self.params).json()
        self.assertIn("confirm", review["actions"])
        self.assertEqual(review["roi"], "2.25")
        args = self.params | {"version": review["version"]}
        for _ in range(2):
            self.assertEqual(submit(self.client, self.path + "confirm/", args).status_code, 204)
        self.assertEqual((PerformanceInput.objects.count(), PerformanceItem.objects.count()), (1, 1))
        old = PerformanceItem.objects.get()
        confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=second.session_metric_id,
            attribution_method_code="HOST_SHARE", gsv_source_capture_id=second.gsv_source_capture_id, attributed_ad_spend="4000",
            attribution_note="核对投放凭据", supersedes_id=second.pk, correction_reason="核对投放凭据",
        ).pk)
        changed = self.client.get(self.path, self.params).json()
        self.assertEqual(changed["roi"], "3")
        self.assertFalse(changed["history"]["adopted"])
        replacement = self.params | {"version": changed["version"]}
        self.assertEqual(submit(self.client, self.path + "confirm/", replacement).status_code, 400)
        self.assertEqual(submit(self.client, self.path + "confirm/", replacement | {"reason": "采用更正投放凭据"}).status_code, 204)
        self.assertEqual(PerformanceItem.objects.get(supersedes=old).status_code, "CONFIRMED")
        self.assertTrue(AuditLog.objects.filter(resource_code="hr.monthly_roi.action.confirm", action="policy.write").exists())

    def test_read_only_grant_crops_amounts_and_denies_outside_or_write(self):
        reader = User.objects.create_user("roireader", PASSWORD, must_change_password=False)
        role = create_role(actor=self.admin, catalog=self.catalog, code="roiscope", name="单部门核查")
        fields = tuple(FieldRule("hr.monthly_roi.field." + k, "PLAIN") for k in
                       ("period_month", "choices", "employment_id", "member_plan_id"))
        grant = lambda dept: replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=(
            GrantRule("hr.monthly_roi.action.view", "CUSTOM", (dept.pk,), fields),))
        grant(self.projects[0].department)
        assign_role(actor=self.admin, catalog=self.catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        review = self.client.get(self.path, self.params)
        self.assertEqual((review.status_code, review.json()), (200, {}))
        self.assertEqual(submit(self.client, self.path + "confirm/", self.params | {"version": "a" * 64}).status_code, 403)
        grant(Department.objects.create(code="elsewhere", name="另一部门"))
        self.assertEqual(self.client.get(self.path, self.params).status_code, 403)
        self.assertEqual(self.client.get("/api/hr/monthly-roi/").json()["results"], [])

    def test_self_scope_cannot_read_second_employee_in_same_project(self):
        person = User.objects.create_user("roihost", PASSWORD, must_change_password=False)
        self.host.employee.account = person
        self.host.employee.save(update_fields=["account"])
        other = record_project_member(
            project_id=self.room.project_id, project_room_id=self.room.pk, role_code="CONTROL",
            employee_id=self.manager.employee_id, valid_from=self.host.hired_on,
        )
        role = create_role(actor=self.admin, catalog=self.catalog, code="roipersonal", name="个人归因只读")
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk,
                               grants=(GrantRule("hr.monthly_roi.action.view", "SELF"),))
        assign_role(actor=self.admin, catalog=self.catalog, role_id=role.pk, user_id=person.pk)
        sign_in(self.client, username=person.username)
        rows = self.client.get("/api/hr/monthly-roi/").json()["results"]
        self.assertEqual(rows, [{"id": self.room_member.pk}])
        self.assertEqual(self.client.get(f"/api/hr/monthly-roi/{other.pk}/", self.params).status_code, 403)

    def test_mixed_plan_shows_month_source_and_records_the_version_reviewed(self):
        self.segment(1, "6000", "2000")
        self.segment(2, "12000", "6000")
        binding = self.roi_binding(mixed=True)
        params = self.params | {"member_plan_id": binding.pk}
        review = self.client.get(self.path, params).json()
        extra, = review["plan_inputs"]
        self.assertEqual((extra["code"], extra["value"], extra["source_version_ids"]),
                         ("project_gsv", "100.012345", [self.metrics[0].pk]))
        self.assertEqual(submit(self.client, self.path + "confirm/", params | {"version": review["version"]}).status_code, 204)
        self.assertEqual(PerformanceInput.objects.get().monthly_metric_id, self.metrics[0].pk)
