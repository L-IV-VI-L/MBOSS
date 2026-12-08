"""联验进度的有效目标、缺数、同项目上期，以及按月结历史等级排名。"""
from datetime import date, datetime

from django.test import TestCase, override_settings
from django.utils import timezone
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.tests import test_workbench
from apps.pm.models import MonthlyMetric, MonthlyTarget, MonthResult, ProjectVersion
from apps.pm.services.board_progress import period_progress
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProgressAndProfitTests(TestCase):
    def setUp(self):
        test_workbench.FinanceWorkbenchTests.setUp(self)
        self.first, self.second = self.projects
        self.aug, self.sep = date(2026, 8, 1), date(2026, 9, 1)
        self.earlier = self.version(self.first, self.aug, 1, "秋季品牌", "A")
        self.newer = self.version(self.first, self.sep, 2, "秋季品牌", "B")
        self.other_version = self.version(self.second, self.aug, 1, "另一个品牌", None)

    def version(self, project, month, revision, name, grade):
        stamp = timezone.make_aware(datetime.combine(month, datetime.min.time()))
        project.versions.filter(effective_to_at=None).update(effective_to_at=stamp)
        return ProjectVersion.objects.create(project=project, revision_no=revision, effective_from_at=stamp,
            department=project.department, department_name_snapshot=project.department.name,
            project_name_snapshot=name, project_status_code=project.status_code, grade_code=grade, recorded_at=stamp)

    def target(self, month, value, previous=None):
        return MonthlyTarget.objects.create(project=self.first, period_month=month, submitted_on=month,
            original_budget_payload={}, target_gsv=value, revision_no=2 if previous else 1, supersedes=previous,
            status_code="DRAFT" if previous else "CONFIRMED", confirmed_at=None if previous else timezone.now())

    def gsv(self, month, version, value, note):
        return MonthlyMetric.objects.create(project=version.project, project_version=version, period_month=month,
            source_system_code="BRAND_STATEMENT", source_record_key=str(month), source_version_key="1",
            source_line_key="1", input_manifest_digest="0"*64, input_manifest={}, final_gsv=value,
            gsv_confirmation_note=note, status_code="CONFIRMED", confirmed_at=timezone.now())

    def result(self, month, version, amount):
        return MonthResult.objects.create(project=version.project, project_version=version, period_month=month,
            calculation_snapshot={"inputs":{}}, calculation_version="test", result_basis_code="CONFIRMED",
            selected_income_amount=amount, total_cost=0, profit_amount=amount, status_code="CONFIRMED",
            confirmed_at=timezone.now())

    def query(self, endpoint, **filters):
        response=self.client.get("/api/pm/"+endpoint+"/", filters)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_confirmed_budget_prior_same_brand_and_unverified_gsv(self):
        self.target(self.aug, 100)
        registered=self.target(self.sep, 160)
        self.target(self.sep, 999, registered)
        self.gsv(self.aug, self.earlier, 50, "八月对账单")
        september=self.gsv(self.sep, self.newer, 120, "九月对账单")
        self.gsv(self.aug, self.other_version, 200, "另一项目对账单")
        data=self.query("monthly-metrics/progress",period_month="2026-09")
        self.assertEqual((data["actual"],data["target"],data["completion"],data["previous"],data["change"]),
                         ("120.00","160.00","75.00","50.00","140.00"))
        september.gsv_confirmation_note="  "
        september.save(update_fields=["gsv_confirmation_note"])
        data=self.query("monthly-metrics/progress",period_month="2026-09")
        self.assertEqual(data["missing_actual"],1)
        self.assertIsNone(data["completion"])

    def test_month_end_snapshot_does_not_reveal_replaced_name_and_calendar_is_inclusive(self):
        self.target(self.sep, 160)
        self.version(self.first, date(2026,9,12), 3, "九月新名称", "C")
        for name,count in (("秋季品牌",0),("九月新名称",1)):
            data=self.query("monthly-metrics/progress",period_month="2026-09",project_name=name)
            self.assertEqual(data["project_months"],count)
        self.assertEqual(period_progress(self.aug,self.sep,date(2026,8,31)),
                         {"days":61,"elapsed":31,"percent":"50.82"})
        self.assertEqual(period_progress(self.aug,self.sep,date(2026,7,1))["elapsed"],0)

    def test_rank_across_pages_ties_negative_ungraded_and_historical_change(self):
        self.result(self.aug,self.earlier,120)
        self.result(self.sep,self.newer,-20)
        self.result(self.aug,self.other_version,100)
        args={"period_month":"2026-08","end_month":"2026-09"}
        for page in (1,2):
            data=self.query("month-results/ranking",**args,page=page,page_size=1)
            self.assertEqual((data["count"],data["total_profit"],data["results"][0]["rank"]), (2,"200.00",1))
        for grade,expected in (("A","120.00"),("B","-20.00"),("__ungraded__","100.00")):
            data=self.query("month-results/ranking",**args,grade_code=grade)
            self.assertEqual((data["count"],data["total_profit"],len(data["results"][0]["months"])),(1,expected,1))
        # 同名次参与全榜核对；仅查八月低于第一名的品牌，仍保留原第二名。
        single=self.query("month-results/ranking", period_month="2026-08", project_name="另一个品牌")
        self.assertEqual((single["total_profit"], single["results"][0]["rank"]), ("100.00", 2))

    def test_denied_target_or_profit_field_protects_report(self):
        rights={resource:"view" for resource in ("pm.month_result","pm.month_metric","pm.monthly_target","pm.project")}
        user=create_operator(admin=self.admin,catalog=get_catalog(),username="limited_progress",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights=rights,menus=set(rights),
            read_fields={"pm.month_result":{"id","period_month","project_id"},"pm.monthly_target":{"id"}})
        self.assertEqual(sign_in(self.client,user.username).status_code,200)
        for endpoint in ("monthly-metrics/progress","month-results/ranking"):
            response=self.client.get("/api/pm/"+endpoint+"/",{"period_month":"2026-08"})
            self.assertEqual(response.status_code,403)

    def test_budget_filter_cannot_disclose_project_name_from_previous_department(self):
        self.target(self.aug, 100)
        self.first.department=self.other
        self.first.save(update_fields=["department"])
        rights={resource:"view" for resource in ("pm.month_metric","pm.monthly_target","pm.project")}
        user=create_operator(admin=self.admin,catalog=get_catalog(),username="transferred_progress",password=PASSWORD,
            department=self.other,department_ids=(self.other.pk,),rights=rights,menus=set(rights),
            company_resources={"pm.month_metric","pm.monthly_target"})
        self.assertEqual(sign_in(self.client,user.username).status_code,200)
        data=self.query("monthly-metrics/progress",period_month="2026-08",project_name="秋季品牌")
        self.assertEqual(data["project_months"],0)
        self.assertIsNone(data["target"])
