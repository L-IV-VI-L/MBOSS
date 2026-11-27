"""从正式接口验收品牌月度对账更正、历史来源、同月实播及跨部门权限。"""
from datetime import timedelta
from decimal import Decimal
from django.test import TestCase, override_settings
from django.utils import timezone
from apps.pm.models import MonthlyMetric
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
from apps.pm.tests import test_sales_expenses as sales
from apps.rbac.services.authorization import FieldRule, GrantRule


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class BrandStatementTests(TestCase):
    protected_role = True
    post = sales.SalesExpenseTests.post
    rules = sales.SalesExpenseTests.rules
    authorize = sales.SalesExpenseTests.authorize

    def setUp(self):
        sales.SalesExpenseTests.setUp(self)
        self.authorize("pm.project", "pm.month_metric")
        self.url = f"/api/pm/projects/{self.project.pk}/brand-statements/"
        # 建立前一个归属月，允许本月收到更正单。时间不依赖验收机器是哪一年。
        self.month = (self.month - timedelta(days=1)).replace(day=1)
        self.project.starts_on = self.month
        self.project.save(update_fields=["starts_on"])
        self.version = self.project.versions.get()
        self.version.effective_from_at = self.version.effective_from_at.replace(
            year=self.month.year, month=self.month.month, day=1)
        self.version.save(update_fields=["effective_from_at"])

    def read(self):
        return self.client.get(self.url, {"period_month": self.month.strftime("%Y-%m")})

    def write(self, base=0, value="80000", reference="品牌确认单 V1", key="brand-first", **extra):
        return self.post(self.url + "register/", {"statement_month": self.month.strftime("%Y-%m"),
            "statement_baseline": base, "statement_amount": value, "statement_reference": reference,
            "statement_received": self.month.isoformat(), **extra}, key=key).status_code

    def seed(self, key="legacy", **facts):
        return record_monthly_metric(project_id=self.project.pk, project_version_id=self.version.pk,
            period_month=self.month, source_system_code="MANUAL", source_record_key=key, source_version_key="1",
            source_line_key="ROOT", input_manifest={}, live_duration_seconds=3600, **facts)

    def test_first_without_live_preserves_unknowns_and_explicit_zero(self):
        self.assertTrue(self.read().json()["editable"])
        self.assertEqual(self.write(value="0"), 204)
        entry = self.project.monthly_metrics.get()
        self.assertEqual(entry.final_gsv, Decimal("0"))
        self.assertIsNone(entry.live_duration_seconds)
        self.assertIsNone(entry.total_gmv)
        self.assertIsNone(entry.implied_refund_rate)
        self.assertEqual(self.write(value="0"), 204)
        self.assertEqual(self.write(value="1"), 400)
        self.assertEqual(self.project.monthly_metrics.count(), 1)

    def test_statement_and_next_month_correction_keep_both_reports(self):
        old = confirm_monthly_metric(self.seed(total_gmv="100000", total_ad_spend="300").pk)
        self.assertEqual(self.write(old.pk), 204)
        first = self.read().json()
        self.assertEqual((first["total_gmv"],first["final_gsv"],first["implied_refund_rate"]),
                         ("100000.000000","80000.000000","0.20000000"))
        # 更正必须收到另一份可定位的凭据，旧窗口和重复单号不能覆盖当前金额。
        received = timezone.localdate().isoformat()
        self.assertEqual(self.write(first["baseline"],"75000",key="reused"), 400)
        self.assertEqual(self.write(old.pk,"75000","更正 V2",key="stale"), 400)
        self.assertEqual(self.write(first["baseline"],"75000","更正 V2",key="correct",statement_received=received), 204)
        second = self.read().json()
        self.assertEqual((second["received_on"], second["implied_refund_rate"]), (received,"0.25000000"))
        self.assertEqual(self.project.monthly_metrics.get(pk=first["baseline"]).final_gsv, Decimal("80000"))
        self.assertEqual(self.project.monthly_metrics.get(pk=second["baseline"]).live_duration_seconds, 3600)
        self.assertFalse(self.project.monthly_metrics.filter(period_month=timezone.localdate().replace(day=1)).exists())
        self.assertEqual(self.write(second["baseline"],"70000","更正 V3",key="out-of-order"),400)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(self.seed("old-import", final_gsv="60000",gsv_confirmation_note="未采用品牌更正单").pk)

    def test_invalid_dates_roles_and_inputs_cannot_register(self):
        for change in ({"statement_amount":"-1"}, {"statement_amount":"0.0000001"}, {"statement_reference":"  "},
                       {"statement_received":(timezone.localdate()+timedelta(days=1)).isoformat()},
                       {"statement_received":(self.month-timedelta(days=1)).isoformat()}, {"statement_baseline":False}):
            self.assertEqual(self.write(**change), 400)
        self.member.role_code = "PROJECT_LEAD"
        self.member.save(update_fields=["role_code"])
        self.assertFalse(self.read().json()["editable"])
        self.assertEqual(self.write(), 403)
        self.assertFalse(self.project.monthly_metrics.exists())

    def test_masked_gmv_hides_refund_and_historical_department_is_required(self):
        before = confirm_monthly_metric(self.seed(total_gmv="100000").pk)
        self.assertEqual(self.write(before.pk),204)
        def view(resource, keys):
            return GrantRule(resource+".action.view", "DEPT", fields=tuple(
                FieldRule(resource+".field."+key, "PLAIN") for key in keys.split()))
        self.rules((view("pm.project","statement_month statement_amount"),
                    view("pm.month_metric","period_month final_gsv implied_refund_rate")))
        result = self.read().json()
        self.assertEqual(result["final_gsv"],"80000.000000")
        for key in ("reference","received_on","total_gmv","implied_refund_rate","baseline"):
            self.assertNotIn(key,result)
        self.project.department = self.other
        self.project.save(update_fields=["department"])
        self.user.department = self.other
        self.user.save(update_fields=["department"])
        self.assertEqual(self.read().status_code,403)

    def test_recomputed_month_links_the_adopted_brand_reference_under_its_own_permissions(self):
        from apps.pm.services.operating_rollups import SOURCE_SYSTEM
        self.assertEqual(self.write(), 204)
        brand = self.project.monthly_metrics.get()
        restored = self.seed("recalculated", total_gmv="100000", final_gsv=brand.final_gsv,
                             gsv_confirmation_note=brand.gsv_confirmation_note)
        # 服务链由实播汇总测试验证；这里使用已冻结的跨版引用核对原单详情读权。
        MonthlyMetric.objects.filter(pk=restored.pk).update(source_system_code=SOURCE_SYSTEM, status_code="CONFIRMED",
            confirmed_at=timezone.now(), input_manifest={"gsv_basis": {"id":brand.pk}})
        url = f"/api/pm/monthly-metrics/{restored.pk}/"
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertIn("品牌确认单 V1", str(first.json()["sections"]))
        # 更正来源的部门与查询行不同，不能透过已获权的月报读出另一部门的品牌单号。
        other_version = self.project.versions.create(revision_no=2, department=self.other,
            department_name_snapshot=self.other.name, project_name_snapshot=self.project.name,
            project_status_code=self.project.status_code, effective_from_at=timezone.now(), recorded_at=timezone.now())
        MonthlyMetric.objects.filter(pk=brand.pk).update(project_version=other_version)
        self.rules((GrantRule("pm.month_metric.action.view", "DEPT", fields=tuple(FieldRule("pm.month_metric.field."+key, "PLAIN")
            for key in ("source_summary","source_version","revision_no","period_month","final_gsv"))),))
        hidden = self.client.get(url)
        self.assertEqual(hidden.status_code, 200)
        self.assertNotIn("品牌确认单 V1", str(hidden.json()))

    def test_inherited_rollup_still_invalidates_gmv_but_preserves_brand_gsv(self):
        from apps.pm.services.operating_rollups import invalidate_rollups_for_live_session, SOURCE_SYSTEM
        from types import SimpleNamespace
        original = confirm_monthly_metric(self.seed(total_gmv="100000",total_ad_spend="200").pk)
        original.source_system_code = SOURCE_SYSTEM
        original.input_manifest = {"origin": SOURCE_SYSTEM, "rollup":{"days":[{"sessions":[{"session_id":987654}]}]}}
        original.save(update_fields=["input_manifest","source_system_code"])
        self.assertEqual(self.write(original.pk),204)
        self.assertIsNone(self.read().json()["total_gmv"])
        invalidate_rollups_for_live_session(SimpleNamespace(pk=987654, business_date=self.month,
            project_room=SimpleNamespace(project_id=self.project.pk)))
        metric = MonthlyMetric.objects.get(pk=self.read().json()["baseline"])
        self.assertIsNotNone(metric.live_fact_invalidated_at)
        self.assertEqual(metric.final_gsv,Decimal("80000"))
