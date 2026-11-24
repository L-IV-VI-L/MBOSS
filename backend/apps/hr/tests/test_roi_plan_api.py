"""正式发布房间方案，从真实角色匹配、原生试算到整月确认；校验回滚和分岗权限。"""
from decimal import Decimal

from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import MemberPlan, PerformancePlan, PerformancePlanVersion
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.tests import test_performance_inputs as fixture
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RoiPlanApiTests(MonthlyRoiFixtures, TestCase):
    """仅预建任用、房间、实播，方案和绑定须由正式经办入口产生。"""
    path = "/api/hr/roi-plans/"

    @classmethod
    def setUpTestData(cls):
        fixture.PerformanceInputTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.catalog = get_catalog()
        self.admin = User.objects.create_superuser("roi-plan-admin", PASSWORD, must_change_password=False)
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.department = self.projects[0].department
        self.client = Client(enforce_csrf_checks=True)
        self.data = dict(project_room_id=self.room.pk, role_code="HOST", plan_name="主播月度 ROI 核对",
                         valid_from="2026-11-01", valid_to="2026-12-01", payout_mode="METRIC_ONLY",
                         sample_gsv="18000", sample_spend="8000", expected_roi="2.25")
        hr = create_operator(admin=self.admin, catalog=self.catalog, username="roi_plan_hr", password=PASSWORD,
            department=self.department, department_ids=[self.department.pk], menus={"hr.roi_plan","hr.monthly_roi"},
            rights={"pm.project_room":"view", "hr.roi_plan":"view create", "hr.monthly_roi":"view confirm"})
        self.assertEqual(sign_in(self.client, hr.username).status_code, 200)

    def publish(self, expected, **overrides):
        response = submit(self.client, self.path, self.data | overrides)
        self.assertEqual(response.status_code, expected, response.content)

    def test_publish_replay_and_confirm_member_month(self):
        self.publish(204)
        self.publish(204, expected_roi="2.250")
        self.assertEqual(PerformancePlan.objects.count(), 1)
        record, = self.client.get(self.path).json()["results"]
        self.assertEqual(record["room_name"], self.room.room.name)
        self.assertEqual((record["sample_gsv"], record["sample_spend"], record["expected_roi"]), ("18000", "8000", "2.25"))
        binding = MemberPlan.objects.get(pk=record["id"])
        self.assertEqual((binding.plan_version_id, binding.plan_version.status_code),
                         (record["plan_version_id"], "CONFIRMED"))
        self.assertEqual(Decimal(binding.trial_snapshot["samples"][0]["actual"]), 0)
        endpoint = f"/api/hr/monthly-roi/{self.room_member.pk}/"
        options = self.client.get(endpoint, {"period_month": "2026-11"}).json()["choices"]["plans"]
        self.assertEqual(options, [{"id": binding.pk, "name": self.data["plan_name"], "version": record["plan_version_id"]}])
        self.segment(1, "6000", "2000")
        self.segment(2, "12000", "6000")
        params = dict(period_month="2026-11", employment_id=self.host.pk, member_plan_id=binding.pk)
        report = self.client.get(endpoint, params).json()
        self.assertEqual(report["roi"], "2.25")
        self.assertEqual(submit(self.client, endpoint + "confirm/", params | {"version": report["version"]}).status_code, 204)
        self.assertEqual(PerformanceItem.objects.get().plan_version_id, binding.plan_version_id)
        self.publish(400, plan_name="同房间重叠方案")
        self.assertEqual(PerformancePlanVersion.objects.count(), 1)
        self.assertEqual(self.client.get(endpoint, {"period_month":"2026-12"}).json()["choices"]["plans"], [])
        self.publish(204, valid_from="2026-12-01", valid_to="2027-01-01", plan_name="次月方案")
        self.assertEqual(self.client.get(endpoint, {"period_month":"2026-11"}).json()["choices"]["plans"], options)
        self.assertEqual(PerformanceItem.objects.get().member_plan_id, binding.pk)

    def test_unconfirmed_mode_role_invalid_trial_or_dates_leave_no_plan(self):
        for change in ({"payout_mode": "PAID"}, {"sample_spend": "0"}, {"sample_gsv": "NaN"}, {"expected_roi": "2.26"},
                       {"role_code": "CONTROL"}, {"valid_from": "2026-12-01"}, {"valid_from": "2026-10-01"},
                       {"valid_to": "2026-10-01"}, {"trial_snapshot": {}}, {"supersedes_id": 1},
                       {"sample_gsv": "1000000000000000", "sample_spend": "0.00000001", "expected_roi": "1"}):
            with self.subTest(change=change):
                self.publish(400, **change)
        self.assertFalse(PerformancePlan.objects.exists())
        self.assertFalse(MemberPlan.objects.exists())
        self.publish(204, sample_gsv="0e+999999999", expected_roi="0")
        row, = self.client.get(self.path).json()["results"]
        self.assertEqual((row["sample_gsv"], row["expected_roi"]), ("0", "0"))

    def test_project_only_reader_has_no_implicit_team_or_plan_access(self):
        """项目读权独立于人员、文档来源及方案写权；同一会话的撤权即时生效。"""
        self.publish(204)
        operator = create_operator(admin=self.admin, catalog=self.catalog, username="team_project_reader",
            password=PASSWORD, department=self.department, department_ids=[self.department.pk], menus={"pm.project"},
            rights={"pm.project":"view"}, read_fields={"pm.project":{"name"}})
        sign_in(self.client, operator.username)
        url = f"/api/pm/projects/{self.room.project_id}/"
        result = self.client.get(url).json()
        self.assertEqual(result["project"], {"id": self.room.project_id, "name": self.room.project.name})
        for key in ("members", "rooms", "plans", "plan_fields", "member_fields"):
            self.assertEqual(result[key], [])
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=operator.roles.get().pk, grants=())
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_two_people_in_same_room_role_receive_one_binding(self):
        """人员不同、直播间和角色相同，整月绩效核对取同一确认版本。"""
        from apps.pm.services.operations import record_project_member
        second = record_project_member(project_id=self.room.project_id, project_room_id=self.room.pk,
            role_code="HOST", employee_id=self.manager.employee_id, valid_from=fixture.MONTH)
        self.publish(204)
        binding = MemberPlan.objects.get()
        for member in (self.room_member, second):
            response = self.client.get(f"/api/hr/monthly-roi/{member.pk}/", {"period_month":"2026-11"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["choices"]["plans"], [
                {"id":binding.pk, "name":self.data["plan_name"], "version":binding.plan_version_id}])

    def test_reuse_same_version_for_another_room_role_and_recheck_source_rights(self):
        """复用不复制版本；遗漏试算读权、无对应成员、越期或方案重叠时拒绝。"""
        from apps.pm.services.operations import record_project_member
        self.publish(204)
        source = MemberPlan.objects.get()
        url = f"{self.path}{source.pk}/bind/"
        target = {key: self.data[key] for key in ("project_room_id", "valid_from", "valid_to")}
        target["role_code"] = "CONTENT"
        self.assertEqual(submit(self.client, url, target).status_code, 400)
        record_project_member(project_id=self.room.project_id, project_room_id=self.room.pk,
            employee_id=self.host.employee_id, role_code="CONTENT", valid_from=fixture.MONTH)
        self.assertEqual(submit(self.client, url, target | {"valid_to": "2027-01-01"}).status_code, 400)
        for _ in range(2):
            self.assertEqual(submit(self.client, url, target).status_code, 204)
        self.assertEqual(MemberPlan.objects.filter(plan_version=source.plan_version).count(), 2)
        self.publish(400, role_code="CONTENT", plan_name="重叠的另一份方案")
        self.assertEqual(PerformancePlanVersion.objects.count(), 1)
        limited = create_operator(admin=self.admin, catalog=self.catalog, username="team_limited", password=PASSWORD,
            department=self.department, department_ids=[self.department.pk], menus=set(),
            rights={"pm.project_room":"view", "hr.roi_plan":"view create"},
            read_fields={"hr.roi_plan":{"plan_name", "plan_version_id", "status_code", "payout_mode"}})
        sign_in(self.client, limited.username)
        self.assertEqual(submit(self.client, url, target).status_code, 403)
        self.assertEqual(MemberPlan.objects.count(), 2)

    def test_existing_general_plan_is_preserved_and_not_marked_metric_only(self):
        legacy = fixture.PerformanceInputTests._binding(self, "personal_gsv")
        self.publish(400)
        row, = self.client.get(self.path).json()["results"]
        self.assertEqual((row["id"], row["plan_version_id"], row["payout_mode"], row["expected_roi"]),
                         (legacy.pk, legacy.plan_version_id, None, None))
        self.assertEqual(PerformancePlanVersion.objects.count(), 1)

    def test_create_scope_source_scope_read_mask_and_revocation(self):
        self.publish(204)
        operator = User.objects.create_user("scope-roi-plan", PASSWORD, department=self.department, must_change_password=False)
        role = create_role(actor=self.admin, catalog=self.catalog, code="scope_roi_plan", name="方案范围核对", protected=True)
        other = Department.objects.create(code="different-roi-scope", name="其他部门")
        def grant(room_dept, write_dept, write_fields):
            grants = (
                GrantRule("pm.project_room.action.view", "CUSTOM", (room_dept.pk,)),
                GrantRule("hr.roi_plan.action.view", "CUSTOM", (self.department.pk,), (
                    FieldRule("hr.roi_plan.field.plan_name", "PLAIN"), FieldRule("hr.roi_plan.field.sample_gsv", "MASKED"))),
                GrantRule("hr.roi_plan.action.create", "CUSTOM", (write_dept.pk,),
                          tuple(FieldRule("hr.roi_plan.field." + key, "HIDDEN", can_write=True) for key in write_fields)),
            )
            replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=grants)
        grant(other, self.department, self.data)
        assign_role(actor=self.admin, catalog=self.catalog, role_id=role.pk, user_id=operator.pk)
        sign_in(self.client, operator.username)
        record, = self.client.get(self.path).json()["results"]
        self.assertEqual(record, {"id": MemberPlan.objects.get().pk, "plan_name": self.data["plan_name"], "sample_gsv": "***"})
        self.publish(403)
        grant(self.department, other, self.data)
        self.publish(403)
        grant(self.department, self.department, set(self.data) - {"payout_mode"})
        self.publish(403)
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=())
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.assertEqual(MemberPlan.objects.count(), 1)
