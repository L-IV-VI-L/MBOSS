"""按真实工作台权限联验确认结算、跨月口径、转部门和跨页汇总。"""
from datetime import date, datetime
from django.test import TestCase, override_settings
from django.utils import timezone
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.tests import test_workbench
from apps.pm.models import Project, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RevenueBoardTests(TestCase):
    def setUp(self):
        test_workbench.FinanceWorkbenchTests.setUp(self)
        self.url = "/api/pm/revenue-board/"
        self.brand = self.projects[0]
        self.snapshot(8, 1, "秋季品牌", Project.Status.ONGOING)
        self.snapshot(9, 2, "新品牌名", Project.Status.ENDED)

    def snapshot(self, month, rev, name, status):
        stamp = timezone.make_aware(datetime(2026, month, 1))
        self.brand.versions.filter(effective_to_at=None).update(effective_to_at=stamp)
        return ProjectVersion.objects.create(project=self.brand, revision_no=rev, effective_from_at=stamp,
            department=self.brand.department, department_name_snapshot=self.brand.department.name,
            project_name_snapshot=name, project_status_code=status, recorded_at=stamp)

    def settle(self, number, month, amount, *, key=None, prior=None, confirm=True, project=None):
        row = record_settlement_feedback(project_id=(project or self.brand).pk, feedback_key=key or number,
            business_period_month=date(2026,7,1), settlement_period_month=date(2026,11,1),
            occurred_at=timezone.make_aware(datetime(2026,month,5)), feedback_kind_code="SETTLEMENT",
            recognized_income_amount="77.00", settlement_amount=amount, financial_record_key=number,
            source_record_key=key or number, source_version_key="2" if prior else "1",
            supersedes_id=prior.pk if prior else None, correction_reason="回核" if prior else None)
        return confirm_settlement_feedback(row.pk) if confirm else row

    def query(self, **kwargs):
        response = self.client.get(self.url, {"period_month":"2026-08","end_month":"2026-10",**kwargs})
        self.assertEqual(response.status_code,200,response.content)
        return response.json()

    def test_all_pages_share_exact_total_and_calendar_divisor_with_empty_month(self):
        prior = self.settle("A8",8,"100.01")
        draft = self.settle("A8",8,"500.02",prior=prior,confirm=False)
        self.settle("A9",9,"199.99")
        self.settle("OTHER",8,"900.00",confirm=False)
        data = self.query(page_size=1)
        self.assertEqual(data["count"],2)
        self.assertEqual(data["summary"],{"total":"300.00","monthly_average":"100.00","month_count":3,"issue_count":0,"source_count":2})
        second = self.query(page=2,page_size=1)
        self.assertEqual(data["summary"],second["summary"])
        self.assertEqual(second["results"][0]["project_name"],"秋季品牌")
        self.assertEqual(data["results"][0]["project_status"],"ENDED")
        confirm_settlement_feedback(draft.pk)
        self.assertEqual(self.query()["summary"]["total"],"700.01")
        selected = self.query(project_status="ONGOING",project_name="秋季",department_name=self.department.name)
        self.assertEqual(selected["summary"]["total"],"500.02")
        self.assertEqual(selected["summary"]["monthly_average"],"166.67")

    def test_missing_amount_duplicate_and_zero_are_distinct_from_empty(self):
        self.assertEqual(self.query()["summary"]["source_count"],0)
        self.settle("ZERO",8,"0")
        self.assertEqual(self.query()["summary"]["total"],"0.00")
        self.settle("MISSING",8,None)
        self.settle("COLLIDE",8,"10",key="ONE")
        self.settle("COLLIDE",8,"11",key="TWO")
        result = self.query()
        self.assertEqual(result["summary"]["issue_count"],3)
        self.assertIsNone(result["summary"]["monthly_average"])
        self.assertEqual(sum(row["recognized_income"] is None for row in result["results"]),3)
        for args in ({"end_month":"2026-07"},{"end_month":"2028-08"},{"project_status":"BAD"}):
            self.assertEqual(self.client.get(self.url,{"period_month":"2026-08",**args}).status_code,400)

    def test_same_document_number_in_another_month_and_project_preserves_precision(self):
        self.settle("SAME", 8, "9007199254740991.99", key="FIRST")
        self.settle("SAME", 8, "0.01", key="OTHER-BRAND", project=self.projects[1])
        self.settle("SAME", 9, "0.01", key="NEXT-MONTH")
        result = self.query()
        self.assertEqual(result["summary"]["total"], "9007199254740992.01")
        self.assertEqual(result["summary"]["issue_count"], 0)
        self.assertEqual(result["summary"]["monthly_average"], "3002399751580330.67")
        # 没有项目快照时，已确认收入仍保留原项目编号，不能借用今名。
        row = next(row for row in result["results"] if row["project_id"] == self.projects[1].pk)
        self.assertIsNone(row["project_name"])

    def viewer(self, name, rights, fields=None):
        user = create_operator(admin=self.admin, catalog=get_catalog(), username=name,password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights=rights,
            menus={"pm.revenue_board"},read_fields=fields)
        self.assertEqual(sign_in(self.client,user.username).status_code,200)

    def test_source_scope_frozen_on_transfer_and_independent_amount_permissions(self):
        self.settle("OLD",8,"12")
        self.brand.department = self.other
        self.brand.save(update_fields=["department"])
        self.settle("NEW",9,"999")
        rights = {"pm.revenue_board":"view","finance.income":"view","pm.project":"view"}
        self.viewer("old_dept",rights)
        data = self.query(department_name=self.department.name)
        self.assertEqual(data["summary"]["total"],"12.00")
        self.assertIsNone(data["results"][0]["project_name"])
        self.assertEqual(self.query(project_name="秋季")["count"],0)
        self.viewer("no_amount",rights,{"finance.income":{"id","project_id","settled_at","recognized_income_amount","status_code"}})
        data = self.query()
        self.assertNotIn("summary",data)
        self.assertNotIn("recognized_income",data["results"][0])
        self.viewer("no_sources",{"pm.revenue_board":"view"})
        self.assertEqual(self.client.get(self.url).status_code,403)

    def test_cannot_filter_hidden_project_snapshot_or_infer_hidden_board_amount(self):
        self.settle("A",8,"12")
        self.viewer("hidden",{"pm.revenue_board":"view","finance.income":"view","pm.project":"view"},
            {"pm.revenue_board":{"period_month","project_id"},"pm.project":{"id"}})
        data = self.query()
        self.assertEqual(data["filter_fields"],[])
        self.assertNotIn("summary",data)
        self.assertNotIn("recognized_income",data["results"][0])
        self.assertEqual(self.client.get(self.url,{"project_name":"秋季"}).status_code,403)
