"""核对收入及利润的冻结归属、实际来源复核和同范围统计。"""

import re
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.project_overview import get_agency_month_overview


SERIES_URL = "/api/preview/project-overview/month-result-series/"
SNAPSHOT_URL = "/api/preview/month-results/{}/snapshot/"
FIRST = date(2026, 11, 1)
SECOND = date(2026, 12, 1)
THIRD = date(2027, 1, 1)


@override_settings(MBOSS_BUSINESS_PREVIEW=True)
class MonthResultSeriesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first_department = Department.objects.create(code="series-a", name="原部门")
        cls.second_department = Department.objects.create(code="series-b", name="调入部门")
        client = Client.objects.create(client_code="C2026110001", code_month=FIRST, sequence_no=1, name="结果样例客户",
                                       create_request_key="series-client", create_request_fingerprint="c" * 64)
        cls.first, cls.second, cls.future = [
            Project.objects.create(
                client=client, code_month=FIRST, sequence_no=index, name=f"品牌 {index}", project_code=f"P202611{index:04d}",
                department=department, starts_on=start, ends_on=end, status_code=status,
                create_request_key=f"series-project-{index}", create_request_fingerprint="p" * 64,
            ) for index, department, start, end, status in (
                (1, cls.second_department, FIRST, date(2026, 12, 15), Project.Status.ENDED),
                (2, cls.second_department, FIRST, None, Project.Status.ONGOING),
                (3, cls.second_department, date(2027, 2, 1), None, Project.Status.ONGOING),
            )
        ]
        cls.original = cls.version(cls.first, 1, FIRST, cls.first_department, "品牌 1 原名", "GRADE-A", end=date(2026, 11, 15))
        cls.changed = cls.version(cls.first, 2, date(2026, 11, 15), cls.second_department, "品牌 1 改名", "GRADE-B",
                                  end=date(2026, 12, 15))
        cls.closed = cls.version(cls.first, 3, date(2026, 12, 15), cls.second_department, "品牌 1 改名", "GRADE-B",
                                 status=Project.Status.ENDED)
        cls.other = cls.version(cls.second, 1, FIRST, cls.second_department, "品牌 2", None)
        cls.version(cls.future, 1, cls.future.starts_on, cls.second_department, "品牌 3", "GRADE-FUTURE")

    @staticmethod
    def version(project, number, start, dept, name, grade, *, end=None, status=Project.Status.ONGOING):
        def midnight(day):
            return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo("Asia/Shanghai"))

        return ProjectVersion.objects.create(
            project=project, revision_no=number, effective_from_at=midnight(start), effective_to_at=midnight(end) if end else None,
            department=dept, department_name_snapshot=dept.name, project_name_snapshot=name, grade_code=grade,
            project_status_code=status, recorded_at=timezone.now(),
        )

    @staticmethod
    def result(version, month, income, cost, *, previous=None, status=ConfirmationStatus.CONFIRMED):
        return MonthResult.objects.create(
            project_id=version.project_id, project_version=version, period_month=month, supersedes=previous,
            revision_no=previous.revision_no + 1 if previous else 1, result_basis_code=MonthResult.Basis.CONFIRMED,
            income_basis_code=MonthResult.IncomeBasis.RECOGNIZED, recognized_income_amount=Decimal(income),
            selected_income_amount=Decimal(income), total_cost=Decimal(cost), profit_amount=Decimal(income) - Decimal(cost),
            calculation_version="PM_MONTH_CONFIRMED_V1", calculation_snapshot={"inputs": {"include_sales_expense": False}},
            status_code=status, confirmed_at=timezone.now() if status == ConfirmationStatus.CONFIRMED else None,
        )

    def http(self, url, query):
        database = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(database))):
            return self.client.get(url, query)

    def series(self, **filters):
        response = self.http(SERIES_URL, {"start_month": FIRST, "end_month": THIRD, **filters})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def settlement(self, month, amount, *, previous=None, confirm=True):
        feedback = record_settlement_feedback(
            project_id=self.first.pk, feedback_key="result-series-income", financial_record_key="result-series-income",
            business_period_month=month, settlement_period_month=month, feedback_kind_code="SETTLEMENT",
            occurred_at=datetime(month.year, month.month, 2, tzinfo=ZoneInfo("Asia/Shanghai")),
            source_record_key="series-settlement", source_version_key=str(previous.revision_no + 1) if previous else "1",
            supersedes_id=previous.pk if previous else None, correction_reason="原财务来源已更正" if previous else None,
            recognized_income_amount=amount, settlement_amount=amount,
        )
        return confirm_settlement_feedback(feedback.pk) if confirm else feedback

    def test_agency_totals_precede_paging_and_keep_unassigned_separate(self):
        self.result(self.original, FIRST, "0.00", "20.00")
        self.result(self.other, FIRST, "200.00", "30.00")
        from apps.pm.services.finance_inputs import confirm_expense_input, record_expense_input

        expense = record_expense_input(
            expense_key="nonproject-expense", assignment_code="UNASSIGNED", period_month=FIRST,
            source_record_key="nonproject-expense", source_version_key="1", expense_category_code="OTHER", amount="80",
        )
        confirm_expense_input(expense.pk)
        arguments = {"period_month": FIRST, "project_ids": [self.first.pk, self.second.pk], "page_size": 1}
        first_page = get_agency_month_overview(**arguments)
        second_page = get_agency_month_overview(**arguments, page=2)
        self.assertEqual([first_page["items"][0]["id"], second_page["items"][0]["id"]], [self.first.pk, self.second.pk])
        for report in (first_page, second_page):
            summary = report["summary"]
            self.assertEqual(summary["matched_count"], 2)
            self.assertEqual(summary["metrics"]["income"]["total"], Decimal("200.00"))
            self.assertEqual(summary["metrics"]["income"]["zero_count"], 1)
            self.assertEqual(summary["metrics"]["total_cost"]["total"], Decimal("50.00"))
            self.assertEqual(summary["profit_margin_percent"], Decimal("75.00"))
            self.assertEqual(report["unassigned"]["expense_without_project_amount"], Decimal("80.00"))
        zero = get_agency_month_overview(period_month=FIRST, project_ids=[self.first.pk])
        self.assertIsNone(zero["summary"]["profit_margin_percent"])

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls")
    def test_agency_preview_returns_missing_amount_and_rejects_duplicate_scope(self):
        self.result(self.original, FIRST, "100.00", "25.00")
        url = "/api/preview/project-overview/agency/"
        response = self.http(url, {"period_month": FIRST, "project_ids": f"{self.first.pk},{self.second.pk}"})
        self.assertEqual(response.status_code, 200, response.content)
        summary = response.json()["summary"]
        self.assertIsNone(summary["metrics"]["profit"]["total"])
        self.assertEqual(summary["metrics"]["profit"]["missing_count"], 1)
        self.assertEqual(summary["metrics"]["profit"]["confirmed_subtotal"], "75.00")
        duplicate = self.http(url, {"period_month": FIRST, "project_ids": f"{self.first.pk},{self.first.pk}"})
        self.assertEqual(duplicate.status_code, 400)

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls")
    def test_exact_frozen_month_and_missing_scope_filters_and_zero_negative_values(self):
        original = self.result(self.original, FIRST, "0.00", "3.10")
        self.result(self.changed, FIRST, "990.00", "1.00", previous=original, status=ConfirmationStatus.DRAFT)
        second = self.result(self.other, FIRST, "-7.25", "-1.25")
        report = self.series()
        self.assertEqual(report["summary"]["matched_count"], 5)
        first_row, second_row = report["items"][:2]
        self.assertEqual((first_row["project_version_id"], first_row["project_name"], first_row["grade_code"], first_row["income"], first_row["profit"]),
                         (self.original.pk, "品牌 1 原名", "GRADE-A", "0.00", "-3.10"))
        self.assertEqual(first_row["attribution_code"], "FROZEN_RESULT")
        self.assertEqual(second_row["result_id"], second.pk)
        self.assertEqual(report["months"][0]["metrics"]["income"]["total"], "-7.25")
        self.assertEqual(report["months"][0]["metrics"]["profit"]["total"], "-9.10")
        self.assertIsNone(report["summary"]["metrics"]["income"]["total"])
        self.assertEqual(report["summary"]["metrics"]["income"]["zero_count"], 1)
        ended = self.series(project_status_code="ENDED", grade_code="GRADE-B", project_id=self.first.pk)
        self.assertEqual(ended["summary"]["matched_count"], 1)
        missing = ended["items"][0]
        self.assertEqual((missing["period_month"], missing["project_version_id"], missing["income_status"], missing["profit_status"], missing["result_id"]),
                         (SECOND.isoformat(), self.closed.pk, "MISSING", "MISSING", None))
        self.assertEqual(missing["attribution_code"], "MONTH_PROJECT_VERSION")
        self.assertEqual(ended["grades"], ["GRADE-A", "GRADE-B"])
        self.assertEqual({item["id"] for item in ended["departments"]}, {self.first_department.pk, self.second_department.pk})
        filtered = self.series(department_id=self.first_department.pk, grade_code="GRADE-A", project_status_code="ONGOING")
        self.assertEqual([row["result_id"] for row in filtered["items"]], [original.pk])
        self.assertEqual(filtered["summary"]["metrics"]["income"]["total"], "0.00")

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls")
    def test_new_confirmed_settlement_masks_only_affected_row_and_no_latest_result_fallback(self):
        actual = self.settlement(FIRST, "28.00")
        result = self.result(self.original, FIRST, "28.00", "5.00")
        MonthResultSource.objects.create(
            result=result, line_no=1, source_kind_code=MonthResultSource.Kind.SETTLEMENT,
            component_code=MonthResultSource.Component.RECOGNIZED_INCOME, settlement_feedback=actual,
            used_amount="28.00", consumption_key="series-income", basis_snapshot={},
        )
        unrelated = self.result(self.other, FIRST, "12.00", "4.00")
        draft = self.settlement(FIRST, "42.00", previous=actual, confirm=False)
        self.assertEqual(self.series()["months"][0]["metrics"]["income"]["total"], "40.00")
        confirm_settlement_feedback(draft.pk)
        stale = self.series()
        affected, unaffected = stale["items"][:2]
        self.assertEqual((affected["result_id"], affected["income_status"], affected["profit_status"]), (result.pk, "NEEDS_REVIEW", "NEEDS_REVIEW"))
        self.assertEqual(affected["source_review_reasons"][0]["code"], "SETTLEMENT_REVISED")
        self.assertEqual((unaffected["result_id"], unaffected["income"], unaffected["profit"]), (unrelated.pk, "12.00", "8.00"))
        self.assertEqual(stale["months"][0]["metrics"]["income"], {
            "total": None, "confirmed_subtotal": "12.00", "confirmed_count": 1, "missing_count": 0, "stale_count": 1, "zero_count": 0,
        })
        fixed = self.result(self.changed, FIRST, "42.00", "5.00", previous=result)
        self.assertEqual(self.series()["items"][0]["result_id"], fixed.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls")
    def test_invalid_filters_and_capped_months_report_exact_returned_scope(self):
        self.result(self.original, FIRST, "16.00", "4.00")
        self.result(self.other, SECOND, "30.00", "10.00")
        with patch("apps.pm.tests.project_overview_preview_urls.MAX_ROWS", 1):
            report = self.series()
        self.assertTrue(report["summary"]["is_capped"])
        self.assertEqual([month["matched_count"] for month in report["months"]], [2, 2, 1])
        self.assertEqual([month["returned_count"] for month in report["months"]], [1, 0, 0])
        self.assertEqual(report["summary"]["metrics"]["profit"]["confirmed_subtotal"], "12.00")
        self.assertIsNone(report["months"][1]["metrics"]["income"]["total"])
        for filters in ({"start_month": "2026-11-02"}, {"end_month": "2026-10-01"}, {"end_month": "2027-11-01"},
                        {"project_status_code": "CONFIRMED"}, {"grade_code": " "}, {"department_id": "-1"}):
            self.assertEqual(self.http(SERIES_URL, {"start_month": FIRST, "end_month": THIRD, **filters}).status_code, 400)

    @override_settings(ROOT_URLCONF="apps.pm.tests.month_results_preview_urls")
    def test_snapshot_pins_result_version_and_original_sources_without_unrelated_month_access(self):
        actual = self.settlement(FIRST, "28.00")
        original = self.result(self.original, FIRST, "28.00", "5.00")
        line = MonthResultSource.objects.create(
            result=original, line_no=1, source_kind_code=MonthResultSource.Kind.SETTLEMENT,
            component_code=MonthResultSource.Component.RECOGNIZED_INCOME, settlement_feedback=actual,
            used_amount="28.00", consumption_key="series-income", basis_snapshot={},
        )
        self.settlement(FIRST, "42.00", previous=actual)
        newer = self.result(self.changed, FIRST, "42.00", "7.00", previous=original)
        draft = self.result(self.changed, FIRST, "50.00", "7.00", previous=newer, status=ConfirmationStatus.DRAFT)
        path = SNAPSHOT_URL.format(original.pk)
        response = self.http(path, {"project_id": self.first.pk})
        self.assertEqual(response.status_code, 200, response.content)
        record = response.json()
        self.assertEqual((record["id"], record["is_current_confirmed"], record["project_version_id"], record["selected_income_amount"], record["profit_amount"]),
                         (original.pk, False, self.original.pk, "28.00", "23.00"))
        self.assertEqual(record["sources_total_count"], 1)
        self.assertEqual(record["sources"], [{
            "id": line.pk, "line_no": 1, "source_kind_code": "SETTLEMENT", "component_code": "RECOGNIZED_INCOME",
            "source_id": actual.pk, "source_revision_no": actual.revision_no, "used_amount": "28.00",
        }])
        self.assertEqual(self.http(path, {"project_id": self.second.pk}).status_code, 404)
        self.assertEqual(self.http(SNAPSHOT_URL.format(draft.pk), {"project_id": self.first.pk}).status_code, 404)
        self.assertEqual(self.http(path, {}).status_code, 400)
