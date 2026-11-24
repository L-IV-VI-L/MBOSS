"""真实项目的多角色计薪、档位边界、复算、授权和正式经营来源。"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import MemberPlan, PerformancePlan
from apps.hr.services.performance_results import (
    calculate_performance_result,
    confirm_performance_result,
    get_performance_item_amounts,
)
from apps.hr.services.project_role_plans import compile_scheme, trial_scheme
from apps.hr.tests import test_performance_inputs as fx
from apps.pm.services.operations import record_project_member
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProjectPayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.admin = User.objects.create_superuser("flow-admin", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, self.admin.username)
        self.path = "/api/hr/project-plans/"
        self.data = {
            "member_id": self.managed_members[0].pk,
            "plan_name": "经理固定绩效",
            "valid_from": fx.MONTH.isoformat(),
            "scheme": {"method": "FIXED", "amount": "45.67", "factors": {}},
            "sample": {},
            "expected": "45.67",
        }

    def test_monthly_manager_publish_is_atomic_and_does_not_write_salary(self):
        payload = {k: self.data[k] for k in ("member_id", "scheme", "sample")}
        trial = submit(self.client, self.path + "trial/", payload)
        self.assertEqual(trial.status_code, 200, trial.content)
        self.assertEqual(trial.json(), {"inputs": [], "amount": "45.67"})
        self.assertEqual(PerformancePlan.objects.count(), 0)
        for data, status in ((self.data | {"expected": "46"}, 400), (self.data, 204), (self.data, 204)):
            resp = submit(self.client, self.path, data)
            self.assertEqual(resp.status_code, status, resp.content)
        binding = MemberPlan.objects.get()
        self.assertEqual((binding.project_id, binding.scope_code), (self.projects[0].pk, "PROJECT"))
        details = self.client.get(f"/api/pm/projects/{binding.project_id}/").json()
        self.assertEqual(details["paid_plans"][0]["plan_name"], "经理固定绩效")
        self.assertFalse(details["plans"])
        url = self.path + str(binding.pk) + "/month-review/"
        data = {"member_id": self.managed_members[0].pk, "period_month": "2026-11"}
        preview = submit(self.client, url, data)
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["amount"], "45.67")
        self.assertIsNone(preview.json()["performance_item_id"])
        self.assertEqual(submit(self.client, url, data | {"version": "0" * 64}).status_code, 400)
        confirm = data | {"version": preview.json()["version"]}
        for _ in range(2):
            response = submit(self.client, url, confirm)
            self.assertEqual(response.status_code, 204, response.content)
        self.assertIsInstance(submit(self.client, url, data).json()["performance_item_id"], int)
        reuse = {"member_id": self.managed_members[1].pk, "valid_from": fx.MONTH.isoformat()}
        for _ in range(2):
            response = submit(self.client, self.path + str(binding.pk) + "/bind/", reuse)
            self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(MemberPlan.objects.filter(plan_version_id=binding.plan_version_id).count(), 2)
        self.assertEqual(PerformancePlan.objects.count(), 1)

    def test_roi_only_grant_cannot_publish_paid_plan_or_read_it(self):
        dept = self.projects[0].department
        operator = create_operator(
            admin=self.admin,
            catalog=self.catalog,
            username="metric-only",
            password=PASSWORD,
            department=dept,
            department_ids=(dept.pk,),
            rights={"hr.roi_plan": "view create", "pm.project": "view"},
            menus={"hr.roi_plan", "pm.project"},
        )
        sign_in(self.client, operator.username)
        self.assertEqual(submit(self.client, self.path, self.data).status_code, 403)
        self.assertEqual(self.client.get(self.path).status_code, 403)

    def test_host_tier_boundaries_and_base(self):
        cfg = {
            "method": "HOST_TIERS",
            "with_base": True,
            "base_gsv": "100",
            "base_rate": ".05",
            "tier_mode": "WHOLE",
            "roi_basis": "gsv",
            "commission": [
                {"from": v, "rate": r} for v, r in (("0", ".1"), ("100", ".2"), ("200", ".3"), ("300", ".4"))
            ],
            "roi_bands": [{"from": v, "rate": r} for v, r in (("0", ".5"), ("1", "1"), ("2", "1.5"))],
        }

        def check(expected, **changes):
            compiled = compile_scheme("HOST", cfg | changes)
            self.assertEqual(
                trial_scheme(compiled, {"personal_gsv": "200", "personal_ad_spend": "100"}), expected
            )

        check("37.50")
        check("22.50", tier_mode="PROGRESSIVE")
        with self.assertRaises(ValidationError):
            check("0", roi_bands=cfg["roi_bands"][:2])
        with self.assertRaises(ValidationError):
            trial_scheme(compile_scheme("HOST", cfg), {"personal_gsv": "0", "personal_ad_spend": "0"})

    def test_assessment_combinations_and_method_reservation(self):
        cfg = {
            "method": "GSV",
            "basis": "project_gsv",
            "rate": ".10",
            "factors": {"gsv": ".6", "settlement": ".4"},
            "combine": "ADD",
        }
        sample = {
            "project_gsv": "1000",
            "target_gsv": "1000",
            "project_settlement": "200",
            "target_settlement": "400",
        }
        for combine, result in (("ADD", "80.00"), ("MUL", "12.00"), ("MIN", "20.00"), ("MAX", "60.00")):
            self.assertEqual(
                trial_scheme(compile_scheme("OPERATOR", cfg | {"combine": combine}), sample), result
            )
        with self.assertRaises(ValidationError):
            trial_scheme(compile_scheme("MANAGER", cfg), sample | {"target_settlement": "0"})
        with self.assertRaises(ValidationError):
            compile_scheme("CONTENT", {"method": "CUSTOM"})

    def test_room_settlement_uses_confirmed_brand_receipt_not_sample(self):
        member = record_project_member(
            project_id=self.room.project_id,
            project_room_id=self.room.pk,
            employee_id=self.host.employee_id,
            role_code="CONTROL",
            valid_from=fx.MONTH,
        )
        data = self.data | {
            "member_id": member.pk,
            "scheme": {"method": "SETTLEMENT", "basis": "project_settlement", "rate": ".1"},
            "sample": {"project_settlement": "99"},
            "expected": "9.90",
        }
        response = submit(self.client, self.path, data)
        self.assertEqual(response.status_code, 204, response.content)
        binding = MemberPlan.objects.get()
        actual = fx.PerformanceInputTests._settlement(self, "role-paid")
        review_url = self.path + str(binding.pk) + "/month-review/"
        params = {"member_id": member.pk, "period_month": "2026-11", "settlement_feedback_id": actual.pk,
                  "coverage_note": "本项目当月全部确认结款"}
        preview = submit(self.client, review_url, params)
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["amount"], "6.00")
        source = fx.PerformanceInputTests._record(
            self,
            binding,
            member_id=member.pk,
            settlement_feedback_id=actual.pk,
            settlement_coverage_note="本项目当月全部确认结款",
            confirm=True,
        )
        item = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("6.00"))
