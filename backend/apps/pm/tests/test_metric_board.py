"""正式月报列表和看板共用期间、来源、历史部门与字段权限。"""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.finance.tests.project_income_browser_data import seed_income_project
from apps.org.models import Department
from apps.pm.models import MonthlyMetric
from apps.pm.services.monthly_metric_totals import filtered_metric_totals
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
from apps.rbac.models import Role
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .metric_board_data import seed_metric_board


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MetricBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("metric_board_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.password = seed_metric_board(cls.admin, catalog)["MBOSS_E2E_BOARD_PASSWORD"]
        cls.sample = MonthlyMetric.objects.get(source_record_key="BOARD-1-1")

    def setUp(self):
        self.assertEqual(sign_in(self.client, "board_operator", self.password).status_code, 200)

    def query(self, **params):
        response = self.client.get("/api/pm/monthly-metrics/", params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_totals_match_all_selected_reports_across_pages_and_revisions(self):
        expected = {"total_gmv":"3303.300033", "final_gsv":"2475.000000"}
        for page in (1, 2):
            report = self.query(page_size=20, page=page, period_month="2026-01", end_month="2026-11")
            self.assertEqual((report["count"], report["filter_totals"]), (22, expected))
            self.assertEqual(report["gmv_page_total"], "3003.000030" if page == 1 else "300.300003")
        self.assertEqual(self.query(project_name="甲", period_month="2026-11")["filter_totals"],
                         {"total_gmv":"100.100001","final_gsv":"75.000000"})
        self.assertEqual(self.query(project_name="没有这个项目")["filter_totals"], {})
        sample = self.sample
        draft = record_monthly_metric(project_id=sample.project_id, project_version_id=sample.project_version_id,
            period_month=sample.period_month, source_system_code="MANUAL", source_record_key=sample.source_record_key,
            source_version_key="2", source_line_key="ROOT", live_duration_seconds=0, input_manifest={},
            total_gmv="0", final_gsv="0", gsv_confirmation_note="原单更正后确认零成交")
        self.assertEqual(self.query()["filter_totals"], expected)
        confirm_monthly_metric(draft.pk)
        self.assertEqual(self.query(project_name="甲", period_month="2026-01")["filter_totals"],
                         {"total_gmv":"0.000000","final_gsv":"0.000000"})

    def test_incomplete_independent_sources_are_not_partial_totals(self):
        original = MonthlyMetric.objects.filter(pk=self.sample.pk)
        # 旧汇总的原实播不再有效，即使失效标记尚未回填也不能给出 GMV 合计。
        original.update(source_system_code="PM_ROLLUP", input_manifest={"rollup":{"days":[{"sessions":[{"session_id":987654321}]}]}})
        self.assertEqual(self.query(page_size=1, page=2)["filter_totals"], {"total_gmv":None,"final_gsv":"2475.000000"})
        original.update(source_system_code="MANUAL", gsv_confirmation_note=" \t ")
        self.assertEqual(self.query()["filter_totals"], {"total_gmv":"3303.300033","final_gsv":None})
        original.update(live_fact_invalidated_at=timezone.now())
        self.assertEqual(self.query()["filter_totals"], {"total_gmv":None,"final_gsv":None})
        original.update(live_fact_invalidated_at=None, total_gmv=None, final_gsv=None)
        self.assertEqual(self.query()["filter_totals"], {"total_gmv":None,"final_gsv":None})

    def test_multi_role_hidden_or_masked_department_cannot_contribute_to_visible_aggregate(self):
        catalog = get_catalog()
        actor = User.objects.get(username="board_operator")
        first_role = Role.objects.get(code="board_operator")
        second_role = create_role(actor=self.admin, catalog=catalog, code="board_limited", name="看板乙部受限")
        assign_role(actor=self.admin, catalog=catalog, role_id=second_role.pk, user_id=actor.pk)

        def grant(role, dept, gsv):
            fields = tuple(FieldRule("pm.month_metric.field."+field, state) for field, state in
                (("total_gmv","PLAIN"), ("final_gsv",gsv), ("department_name","PLAIN")))
            rule = GrantRule("pm.month_metric.action.view", "CUSTOM", (dept.pk,), fields)
            replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=(rule,))

        first = Department.objects.get(code="BOARD-1")
        second = Department.objects.get(code="BOARD-2")
        grant(first_role, first, "PLAIN")
        for state in ("MASKED", "HIDDEN"):
            grant(second_role, second, state)
            self.assertEqual(self.query(page_size=1)["filter_totals"], {"total_gmv":"3303.300033"})
            self.assertEqual(self.query(department_name=first.name)["filter_totals"],
                             {"total_gmv":"1101.100011","final_gsv":"825.000000"})
        assign_role(actor=self.admin, catalog=catalog, role_id=first_role.pk, user_id=actor.pk, remove=True)
        self.assertEqual(self.query()["filter_totals"], {"total_gmv":"2202.200022"})


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ConcurrentMetricBoardTests(TransactionTestCase):
    def test_new_confirmation_between_page_and_summary_appears_on_next_request(self):
        """另一连接在表格读取完毕后确认新版，本次合计按原版返回，刷新后两处同步。"""
        admin = User.objects.create_superuser("board_reader_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        password = seed_income_project(admin, catalog)["MBOSS_E2E_INCOME_FINANCE_PASSWORD"]
        self.assertEqual(sign_in(self.client, "browser_income_finance", password).status_code, 200)
        current = MonthlyMetric.objects.get(source_record_key="FIN02-GSV", revision_no=2)
        new = record_monthly_metric(project_id=current.project_id, project_version_id=current.project_version_id,
            period_month=current.period_month, source_system_code="MANUAL", source_record_key=current.source_record_key,
            source_version_key="3", source_line_key="ROOT", live_duration_seconds=0, input_manifest={},
            total_gmv="10", final_gsv="8", gsv_confirmation_note="新核对单")
        def publish():
            try:
                confirm_monthly_metric(new.pk)
            finally:
                connections.close_all()

        def after_page(rows, policy):
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(publish).result(timeout=20)
            return filtered_metric_totals(rows, policy)

        endpoint = "/api/pm/monthly-metrics/"
        def amounts():
            response = self.client.get(endpoint, {"period_month":"2026-09"})
            self.assertEqual(response.status_code, 200, response.content)
            data = response.json()
            row, = data["results"]
            self.assertEqual(data["filter_totals"], {key:row[key] for key in ("total_gmv","final_gsv")})
            return row["total_gmv"], row["final_gsv"]

        with patch("apps.pm.urls.filtered_metric_totals", side_effect=after_page):
            self.assertEqual(amounts(), ("12345.123456","9250.125000"))
        self.assertEqual(amounts(), ("10.000000","8.000000"))
