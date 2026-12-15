"""核对收入台账所用的项目月度目标、正式 GSV、扣罚及其历史原单。"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from apps.finance.services.project_income_sources import get_project_sources
from apps.org.models import Department
from apps.pm.models import MonthlyMetric, MonthlyTarget, ProjectVersion
from apps.pm.services.close_review import month_versions
from apps.pm.services.finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
from apps.pm.tests import test_project_overview


class ProjectIncomeSourceTests(TestCase):
    month = date(2026, 11, 1)

    @classmethod
    def setUpTestData(cls):
        # 沿用项目看板的两个当月品牌、下一月才建的品牌，以及已确认目标的更正草稿。
        test_project_overview.ProjectComparisonTests.setUpTestData.__func__(cls)

    def test_latest_confirmed_rows_keep_precision_and_sources_for_paged_projects(self):
        target = MonthlyTarget.objects.get(project=self.first, revision_no=1)
        target.target_settlement = "750.00"
        target.save(update_fields=["target_settlement"])
        metric = MonthlyMetric.objects.get(project=self.first)
        # 纠正实播事实仅令经营时长/GMV 待复核，单独确认的月 GSV 保留精度。
        metric.live_fact_invalidated_at = timezone.now()
        metric.save(update_fields=["live_fact_invalidated_at"])
        fields = dict(project_id=self.first.pk, period_month=self.month, source_record_key="FIN-PEN-NOV",
                      source_system_code="FINANCE", source_line_key="LINE-4", source_reference="十一月对账第四行")
        penalty = confirm_monthly_finance_input(record_monthly_finance_input(
            **fields, source_version_key="signed", project_penalty="9.50").pk)
        revised = record_monthly_finance_input(**fields, source_version_key="signed-2", project_penalty="0",
            supersedes_id=penalty.pk, correction_reason="核销扣罚更正")
        versions = list(month_versions(self.month))
        # 目标、经营月报、财务旧输入和经理独立扣罚各批量读取一次。
        with self.assertNumQueries(4):
            rows = get_project_sources(versions, self.month, detail=True)
        self.assertNotIn(self.future.pk, rows)
        first, second = rows[self.first.pk], rows[self.second.pk]
        self.assertEqual((first["planned_gsv"], first["planned_settlement"], first["actual_gsv"], first["penalty_amount"]),
                         ("20.000000", "750.00", "10.005001", "9.50"))
        target_source = {"source_type": "项目月度目标", "source_id": target.pk, "revision_no": 1}
        self.assertEqual(first["sources"]["planned_gsv"], target_source)
        self.assertEqual(first["sources"]["planned_settlement"], target_source)
        self.assertEqual(first["sources"]["actual_gsv"]["source_id"], metric.pk)
        self.assertEqual(first["sources"]["penalty_amount"], {
            "source_type":"项目月度财务输入", "source_id":penalty.pk, "revision_no":1, "document_no":"FIN-PEN-NOV",
            "source_version":"signed", "source_line":"LINE-4", "source_reference":"十一月对账第四行",
        })
        self.assertEqual((second["actual_gsv"], second["planned_settlement"], second["penalty_amount"]),
                         ("0.000000", None, None))
        self.assertNotIn("penalty_amount", second["sources"])
        confirm_monthly_finance_input(revised.pk)
        reread = get_project_sources(versions, self.month)
        self.assertEqual(reread[self.first.pk]["penalty_amount"], "0.00")
        self.assertNotIn("sources", reread[self.first.pk])

    def test_missing_field_in_confirmed_successor_does_not_select_an_older_or_later_month(self):
        self.draft.target_gsv = None
        self.draft.target_settlement = "1000.00"
        self.draft.status_code = "CONFIRMED"
        self.draft.confirmed_at = timezone.now()
        self.draft.save()
        later_month = date(2026, 12, 1)
        MonthlyTarget.objects.create(project=self.first, period_month=later_month, submitted_on=later_month,
            target_gsv="9876.54", original_budget_payload={}, status_code="CONFIRMED", confirmed_at=timezone.now())
        november = get_project_sources(month_versions(self.month), self.month, detail=True)[self.first.pk]
        december = get_project_sources(month_versions(later_month), later_month)[self.first.pk]
        self.assertIsNone(november["planned_gsv"])
        self.assertEqual(november["planned_settlement"], "1000.00")
        self.assertEqual(november["sources"]["planned_settlement"],
                         {"source_type": "项目月度目标", "source_id": self.draft.pk, "revision_no": self.draft.revision_no})
        self.assertEqual(december["planned_gsv"], "9876.540000")
        self.assertIsNone(december["actual_gsv"])

    def test_project_month_owner_and_metric_owner_are_independently_traceable(self):
        old = self.first.versions.get()
        change = datetime(2026, 11, 22, tzinfo=ZoneInfo("Asia/Shanghai"))
        dept = Department.objects.create(code="nov22", name="新归属部门")
        old.effective_to_at = change
        old.save(update_fields=["effective_to_at"])
        held = ProjectVersion.objects.create(project=self.first, revision_no=2, effective_from_at=change,
            department=dept, department_name_snapshot="新部门快照", project_name_snapshot="新项目快照",
            project_status_code="ONGOING", recorded_at=timezone.now())
        self.first.department = dept
        self.first.save(update_fields=["department"])
        rows = get_project_sources(month_versions(self.month), self.month, detail=True)
        month = rows[self.first.pk]
        self.assertEqual((month["department_name"], month["project_name"], month["project_code"]),
                         ("新部门快照", "新项目快照", self.first.project_code))
        self.assertEqual(month["sources"]["department_name"]["source_id"], held.pk)
        self.assertEqual(month["metric_department_id"], old.department_id)
