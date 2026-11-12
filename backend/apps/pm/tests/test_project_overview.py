"""核对横向对比与项目月度看板的确认版本、金额和覆盖。"""

from datetime import date, datetime
from decimal import Decimal
import re
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, MonthlyMetric, MonthlyTarget, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.project_overview import compare_project_month_gsv


OVERVIEW_URL = "/api/preview/project-overview/"


class ProjectComparisonTests(TestCase):
    month = date(2026, 11, 1)

    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="compare", name="对比部门")
        client = Client.objects.create(client_code="C2026110001", code_month=cls.month, sequence_no=1, name="样例客户",
                                       create_request_key="compare-client", create_request_fingerprint="c" * 64)
        projects = []
        for seq, start in enumerate((cls.month, cls.month, date(2026, 12, 1)), 1):
            project = Project.objects.create(client=client, code_month=cls.month, sequence_no=seq, name=f"品牌 {seq}",
                                             project_code=f"P202611{seq:04d}", department=department, starts_on=start,
                                             create_request_key=f"compare-project-{seq}", create_request_fingerprint="p" * 64)
            version = ProjectVersion.objects.create(project=project, revision_no=1, project_name_snapshot=f"品牌 {seq} 历史名称",
                department=department, department_name_snapshot=department.name, project_status_code=Project.Status.ONGOING,
                effective_from_at=datetime(start.year, start.month, start.day, tzinfo=ZoneInfo("Asia/Shanghai")), recorded_at=timezone.now())
            projects.append((project, version))
        (cls.first, first_version), (cls.second, second_version), (cls.future, _) = projects

        def actual(project, version, gsv):
            return MonthlyMetric.objects.create(project=project, project_version=version, period_month=cls.month, final_gsv=gsv,
                source_system_code="MANUAL", source_record_key=f"compare-{project.pk}", source_version_key="1", source_line_key="ROOT",
                live_duration_seconds=0, input_manifest_digest="a" * 64, input_manifest={}, gsv_confirmation_note="确认月报",
                status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())

        def target(project, value, revision=1, status=ConfirmationStatus.CONFIRMED):
            return MonthlyTarget.objects.create(project=project, period_month=cls.month, revision_no=revision,
                submitted_on=cls.month, target_gsv=value, original_budget_payload={}, status_code=status,
                confirmed_at=timezone.now() if status == ConfirmationStatus.CONFIRMED else None)

        actual(cls.first, first_version, Decimal("10.005001"))
        actual(cls.second, second_version, Decimal("0"))
        target(cls.first, Decimal("20"))
        cls.draft = target(cls.first, Decimal("10"), revision=2, status=ConfirmationStatus.DRAFT)
        target(cls.second, Decimal("0"))

    def test_versions_and_reasons_remain_attached_to_selected_projects(self):
        selected = [self.second.pk, self.future.pk, self.first.pk]
        second, future, first = compare_project_month_gsv(project_ids=selected, period_month=self.month)
        self.assertEqual([second["id"], future["id"], first["id"]], selected)
        self.assertEqual(second["gsv"], Decimal("0"))
        self.assertEqual((second["gsv_progress"], second["progress_issue"]), (None, "ZERO_TARGET"))
        self.assertEqual((future["gsv"], future["progress_issue"]), (None, "OUTSIDE_PERIOD"))
        self.assertEqual((first["project_name"], first["target_revision"], first["gsv_progress"]), ("品牌 1 历史名称", 1, Decimal("50.03")))

        self.draft.status_code = ConfirmationStatus.CONFIRMED
        self.draft.confirmed_at = timezone.now()
        self.draft.save(update_fields=["status_code", "confirmed_at"])
        changed = compare_project_month_gsv(project_ids=selected, period_month=self.month)[-1]
        self.assertEqual((changed["metric_revision"], changed["target_revision"], changed["gsv_progress"]), (1, 2, Decimal("100.05")))

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_endpoint_serializes_decimal_strings_and_rejects_invalid_scope(self):
        url = "/api/preview/project-overview/comparison/"
        query = {"period_month": self.month.isoformat(), "project_ids": f"{self.first.pk},{self.second.pk}"}
        test_database = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(test_database))):
            response = self.client.get(url, query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["items"][0]["gsv"], "10.005001")
            self.assertEqual(response.json()["items"][0]["gsv_progress"], "50.03")
            for scope in ({"project_ids": str(self.first.pk)}, {"project_ids": f"{self.first.pk},{self.first.pk}"},
                          {"project_ids": f"{self.first.pk},x"}, {"period_month": "2026-11-02"}):
                with self.subTest(scope=scope):
                    self.assertEqual(self.client.get(url, query | scope).status_code, 400)

    def _overview(self, **scope):
        test_database = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(test_database))):
            response = self.client.get(OVERVIEW_URL, {"period_month": self.month.isoformat(), **scope})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _month_result(self, project, income, cost):
        return MonthResult.objects.create(
            project=project, project_version=project.versions.order_by("-revision_no").first(), period_month=self.month,
            result_basis_code=MonthResult.Basis.CONFIRMED, income_basis_code=MonthResult.IncomeBasis.RECOGNIZED,
            selected_income_amount=Decimal(income), recognized_income_amount=Decimal(income), total_cost=Decimal(cost),
            profit_amount=Decimal(income) - Decimal(cost), status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
            calculation_version="PM_MONTH_CONFIRMED_V1", calculation_snapshot={"inputs": {"include_sales_expense": False}},
        )

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_month_summary_exact_project_and_historical_department_share_the_table_scope(self):
        department = Department.objects.create(code="month-overview-b", name="月度调入部门")
        moment = datetime(2026, 11, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.second.versions.update(effective_to_at=moment)
        ProjectVersion.objects.create(
            project=self.second, revision_no=2, effective_from_at=moment, recorded_at=timezone.now(),
            project_name_snapshot="品牌 2 调入后名称", department=department,
            department_name_snapshot=department.name, project_status_code=Project.Status.ONGOING,
        )
        self._month_result(self.first, "0.00", "5.00")
        self._month_result(self.second, "-7.25", "-1.25")

        all_projects = self._overview()
        self.assertEqual([row["id"] for row in all_projects["items"]], [self.first.pk, self.second.pk])
        summary = all_projects["summary"]
        self.assertEqual(summary["metrics"]["gsv"]["total"], "10.005001")
        self.assertEqual(summary["metrics"]["income"]["total"], "-7.25")
        self.assertEqual(summary["metrics"]["income"]["zero_count"], 1)
        self.assertEqual(summary["metrics"]["total_cost"]["total"], "3.75")
        self.assertEqual(summary["metrics"]["profit"]["total"], "-11.00")
        self.assertEqual(summary["gsv_completion"]["status_code"], "TARGET_ZERO")
        self.assertEqual(summary["gsv_completion"]["target_positive_count"], 1)
        self.assertEqual(summary["gsv_completion"]["target_zero_count"], 1)
        self.assertIsNone(summary["gsv_completion"]["value"])

        one = self._overview(project_id=self.first.pk, department_id=self.first.department_id)
        self.assertEqual([row["id"] for row in one["items"]], [self.first.pk])
        self.assertEqual(one["summary"]["matched_count"], 1)
        self.assertEqual(one["summary"]["metrics"]["income"]["total"], "0.00")
        self.assertEqual(one["summary"]["gsv_completion"]["value"], one["items"][0]["gsv_progress"])
        self.assertEqual(one["items"][0]["target_revision"], 1)
        other = self._overview(department_id=department.pk)
        self.assertEqual([row["id"] for row in other["items"]], [self.second.pk])
        self.assertEqual(other["summary"]["metrics"]["total_cost"]["total"], "-1.25")
        self.assertEqual(other["summary"]["metrics"]["gsv"]["zero_count"], 1)
        self.assertEqual(other["summary"]["metrics"]["gsv"]["total"], "0.000000")
        empty = self._overview(project_id=self.first.pk, department_id=department.pk)
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["summary"]["matched_count"], 0)
        self.assertIsNone(empty["summary"]["metrics"]["gsv"]["confirmed_subtotal"])
        self.assertEqual(empty["summary"]["gsv_completion"]["status_code"], "NO_ROWS")

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_month_summary_separates_missing_and_actual_stale_fields(self):
        result = self._month_result(self.first, "0.00", "5.00")
        facts = {
            "project_id": self.first.pk, "feedback_key": "overview-income", "business_period_month": self.month,
            "settlement_period_month": self.month, "feedback_kind_code": "SETTLEMENT", "financial_record_key": "overview-income",
            "occurred_at": datetime(2026, 11, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai")), "source_record_key": "overview-income",
        }
        actual = confirm_settlement_feedback(record_settlement_feedback(
            **facts, source_version_key="1", recognized_income_amount="0.00",
        ).pk)
        MonthResultSource.objects.create(
            result=result, line_no=1, source_kind_code="SETTLEMENT", component_code="RECOGNIZED_INCOME",
            settlement_feedback=actual, used_amount="0.00", consumption_key="settlement-overview", basis_snapshot={},
        )
        correction = record_settlement_feedback(
            **facts, source_version_key="2", recognized_income_amount="-4.00",
            supersedes_id=actual.pk, correction_reason="核对确认收入",
        )
        draft = self._overview()["summary"]["metrics"]
        self.assertEqual(draft["income"], {
            "total": None, "confirmed_subtotal": "0.00", "confirmed_count": 1, "missing_count": 1, "stale_count": 0, "zero_count": 1,
        })
        self.assertEqual(draft["total_cost"]["confirmed_subtotal"], "5.00")
        confirm_settlement_feedback(correction.pk)
        after = self._overview()["summary"]["metrics"]
        self.assertEqual(after["income"], {
            "total": None, "confirmed_subtotal": None, "confirmed_count": 0, "missing_count": 1, "stale_count": 1, "zero_count": 0,
        })
        self.assertEqual(after["profit"]["stale_count"], 1)
        self.assertEqual(after["total_cost"], draft["total_cost"])
        self.assertEqual(after["gsv"], draft["gsv"])

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_month_summary_cap_keeps_only_a_labelled_subtotal_and_narrowing_restores_totals(self):
        self._month_result(self.first, "1.00", "5.00")
        self._month_result(self.second, "2.00", "3.00")
        with patch("apps.pm.tests.project_overview_preview_urls.MAX_ROWS", 1):
            capped = self._overview()
            narrow = self._overview(project_id=self.first.pk)
        self.assertEqual([row["id"] for row in capped["items"]], [self.first.pk])
        summary = capped["summary"]
        self.assertEqual((summary["matched_count"], summary["returned_count"], summary["is_capped"]), (2, 1, True))
        self.assertTrue(all(item["total"] is None for item in summary["metrics"].values()))
        self.assertEqual(summary["metrics"]["income"]["confirmed_subtotal"], "1.00")
        self.assertEqual(summary["gsv_completion"]["status_code"], "CAPPED")
        self.assertIsNone(summary["gsv_completion"]["value"])
        self.assertFalse(narrow["summary"]["is_capped"])
        self.assertEqual(narrow["summary"]["metrics"]["income"]["total"], "1.00")
        self.assertEqual(narrow["summary"]["gsv_completion"]["value"], "50.03")
