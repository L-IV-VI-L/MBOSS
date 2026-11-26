"""按同一确认版本核对月退款率、旧月报、草稿隔离及权限变化后的再查询。"""
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.finance.tests.project_income_browser_data import seed_income_project
from apps.org.models import Department
from apps.pm.models import MonthlyMetric
from apps.rbac.models import Role
from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MonthlyRefundQueryTests(TestCase):
    endpoint = "/api/pm/monthly-metrics/"

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("monthly_rate_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.password = seed_income_project(cls.admin, catalog)["MBOSS_E2E_INCOME_FINANCE_PASSWORD"]
        cls.first, cls.second = MonthlyMetric.objects.filter(source_record_key="FIN02-GSV").order_by("revision_no")
        cls.role = Role.objects.get(code="browser_income_finance")

    def setUp(self):
        self.assertEqual(sign_in(self.client, "browser_income_finance", self.password).status_code, 200)

    def detail(self, row):
        return self.client.get(f"{self.endpoint}{row.pk}/")

    def test_legacy_rate_and_latest_confirmed_version_are_independent(self):
        MonthlyMetric.objects.filter(pk__in=[self.first.pk, self.second.pk]).update(implied_refund_rate=None)
        response = self.client.get(self.endpoint, {"period_month": "2026-09"})
        self.assertEqual(response.status_code, 200, response.content)
        row, = response.json()["results"]
        self.assertEqual((row["id"], row["implied_refund_rate"]), (self.second.pk, "0.25070616"))
        self.assertEqual(self.detail(self.first).json()["implied_refund_rate"], "0.20000000")
        self.assertEqual(self.detail(self.second).json()["implied_refund_rate"], "0.25070616")
        self.assertFalse(MonthlyMetric.objects.filter(pk__in=[self.first.pk, self.second.pk],
                                                      implied_refund_rate__isnull=False).exists())
        MonthlyMetric.objects.filter(pk=self.second.pk).update(gsv_confirmation_note=" ")
        self.assertIsNone(self.detail(self.second).json()["implied_refund_rate"])
        self.assertEqual(self.detail(self.first).json()["implied_refund_rate"], "0.20000000")

    def test_stale_and_unconfirmed_sources_do_not_publish_a_rate(self):
        MonthlyMetric.objects.filter(pk=self.first.pk).update(live_fact_invalidated_at=timezone.now())
        historical = self.detail(self.first).json()
        self.assertTrue(historical["requires_source_review"])
        self.assertIsNone(historical["implied_refund_rate"])
        self.assertIsNone(historical["total_gmv"])
        zero = self.client.get(self.endpoint, {"period_month": "2026-10"}).json()["results"][0]
        self.assertIsNone(zero["implied_refund_rate"])
        MonthlyMetric.objects.filter(pk=self.second.pk).update(status_code="DRAFT", confirmed_at=None)
        self.assertIn(self.detail(self.second).status_code, (403, 404))
        self.assertEqual(self.client.get(self.endpoint, {"period_month": "2026-09"}).json()["results"][0]["id"],
                         self.first.pk)

    def test_history_rechecks_amount_fields_and_department(self):
        dept = self.second.project_version.department_id
        def grant(department, states):
            fields = tuple(FieldRule(f"pm.month_metric.field.{key}", state) for key, state in states.items())
            replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=self.role.pk,
                                   grants=(GrantRule("pm.month_metric.action.view", "CUSTOM", (department,), fields),))

        plain = dict(total_gmv="PLAIN", final_gsv="PLAIN", implied_refund_rate="PLAIN")
        for key in plain:
            grant(dept, plain | {key: "MASKED"})
            expected = "***" if key == "implied_refund_rate" else None
            self.assertEqual(self.detail(self.first).json()["implied_refund_rate"], expected)
            self.assertEqual(self.client.get(self.endpoint, {"page_size": 1}).json()["results"][0]["implied_refund_rate"], expected)
        grant(dept, plain | {"implied_refund_rate": "HIDDEN"})
        self.assertNotIn("implied_refund_rate", self.detail(self.first).json())
        grant(Department.objects.create(name="其他部门", code="RATE-OTHER").pk, plain)
        self.assertEqual(self.client.get(self.endpoint).json()["count"], 0)
        self.assertIn(self.detail(self.first).status_code, (403, 404))
