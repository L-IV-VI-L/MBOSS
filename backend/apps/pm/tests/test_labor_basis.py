"""项目人工分摊列表保留原单依据，范围、名称、人员分类和金额分别授权。"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.org.models import Department
from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.pm.allocation_models import LaborAllocationBatch
from apps.pm.models import Project, ProjectMember
from apps.pm.tests.labor_basis_data import seed_labor_basis
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class LaborBasisTests(TestCase):
    url = "/api/pm/labor-shares/"

    @classmethod
    def setUpTestData(cls):
        catalog = get_catalog()
        cls.admin = User.objects.create_superuser("basis_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.credentials = seed_labor_basis(cls.admin, catalog)

    def rows(self, username):
        sign_in(self.client, username, self.credentials["MBOSS_E2E_"+username.upper()+"_PASSWORD"])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.json()["results"]

    def prepare(self, label, group, user="labor_writer", departments=None):
        secret = PASSWORD if user=="basis_admin" else self.credentials["MBOSS_E2E_LABOR_WRITER_PASSWORD"]
        sign_in(self.client,user,secret)
        cost = EmployeeMonthCost.objects.get(employee__full_name="样例"+label)
        data = {"cost_id":cost.pk,"personnel_group_code":group,"department_ids":departments or []}
        return data, self.client.post(self.url+"count-review/", data, content_type="application/json")

    def submit_share(self, data, report, amounts=None):
        lines = [{"project_id":p["id"]} for p in report["projects"]]
        if amounts is not None:
            for line, amount in zip(lines,amounts,strict=True):
                line["amount"] = amount
        return self.client.post(self.url+"count-confirm/", {**data,"basis":report["basis"],
            "prior_batch_id":report["prior_batch_id"],"change_reason":"本月核对原始项目范围","lines":lines},
            content_type="application/json").status_code

    def test_manual_changed_scope_and_correction(self):
        data, response = self.prepare("月中场控","CONTROLLER")
        self.assertEqual(response.status_code,200)
        report = response.json()
        self.assertTrue(report["manual"])
        self.assertEqual(self.submit_share(data,report),400)
        self.assertEqual(self.submit_share(data,report,["900","200"]),400)
        self.assertEqual(self.submit_share(data,report,["900","300"]),204)
        self.assertEqual(self.submit_share(data,report,["900","300"]),204)
        self.assertEqual(self.submit_share(data,report,["800","400"]),400)
        updated = self.client.post(self.url+"count-review/",data,content_type="application/json").json()
        self.assertEqual(self.submit_share(data,updated,["800","400"]),204)
        self.assertEqual(LaborAllocationBatch.objects.filter(batch_code__startswith="WB-COUNT-").count(),2)

    def test_full_month_and_changed_effective_dates(self):
        data, response = self.prepare("整月内容","CONTENT")
        report = response.json()
        self.assertFalse(report["manual"])
        self.assertEqual([p["suggested"] for p in report["projects"]],["600.00","600.00"])
        self.assertEqual(self.submit_share(data,report),204)
        full = ProjectMember.objects.filter(employee__full_name="样例整月内容").first()
        full.valid_from = full.valid_from.replace(day=10)
        full.save(update_fields=["valid_from"])
        projected = self.client.get(self.url).json()["results"]
        self.assertEqual([row["needs_review"] for row in projected if row["employee_name"] == "样例整月内容"], [True, True])
        data, response = self.prepare("月中场控","CONTROLLER")
        report = response.json()
        member = ProjectMember.objects.filter(employee__full_name="样例月中场控").latest("valid_from")
        member.valid_from=member.valid_from.replace(day=19)
        member.save(update_fields=["valid_from"])
        self.assertEqual(self.submit_share(data,report,["800","400"]),400)

    def test_member_dates_and_project_lifetime_must_overlap(self):
        """按项目结束日当天仍可承担；任期从次日开始时排除该项目。"""
        project = Project.objects.get(project_code="LB-2")
        Project.objects.filter(pk=project.pk).update(ends_on=date(2026, 8, 20))
        data, response = self.prepare("月中场控", "CONTROLLER")
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertTrue(report["manual"])
        self.assertEqual(report["projects"][1]["periods"], [["2026-08-20", "2026-08-21"]])
        Project.objects.filter(pk=project.pk).update(ends_on=date(2026, 8, 19))
        self.assertEqual(self.submit_share(data, report, ["900", "300"]), 400)
        current = self.client.post(self.url+"count-review/", data, content_type="application/json").json()
        self.assertEqual([p["name"] for p in current["projects"]], ["均摊甲品牌"])
        self.assertFalse(current["manual"])
        self.assertEqual(current["projects"][0]["suggested"], "1200.00")

    def test_manager_range_clipped_to_project_open_days(self):
        """选定部门内的项目也按业务月的实际运营期间核对。"""
        Project.objects.filter(project_code="LB-2").update(starts_on=date(2026, 8, 6), ends_on=date(2026, 8, 21))
        departments = [Department.objects.get(code="LB-LOCAL").pk]
        data, response = self.prepare("选部门经理", "DEPT_MANAGER", "basis_admin", departments)
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertEqual(len(report["projects"]), 2)
        self.assertTrue(report["manual"])
        pair, = report["projects"][1]["periods"]
        zone = ZoneInfo("Asia/Shanghai")
        self.assertEqual([datetime.fromisoformat(value).astimezone(zone) for value in pair],
                         [datetime(2026, 8, day, tzinfo=zone) for day in (6, 22)])
        self.assertEqual(self.submit_share(data, report, ["1200.00", "0.00"]), 204)

    def test_missing_destination_cannot_shrink_denominator(self):
        data, response = self.prepare("整月内容","CONTENT")
        report = response.json()
        Project.objects.filter(pk=report["projects"][1]["id"]).update(department=Department.objects.get(code="LB-OTHER"))
        self.assertEqual(self.client.post(self.url+"count-review/",data,content_type="application/json").status_code,403)
        self.assertEqual(self.submit_share(data,report),403)
        self.assertFalse(LaborAllocationBatch.objects.filter(batch_code__startswith="WB-COUNT-").exists())

    def test_selected_manager_departments_are_superuser_only(self):
        departments = list(Department.objects.filter(code__in=["LB-LOCAL","LB-OTHER"]).values_list("pk",flat=True))
        data, response = self.prepare("选部门经理","DEPT_MANAGER",departments=departments)
        self.assertEqual(response.status_code,403)
        data, response = self.prepare("选部门经理","DEPT_MANAGER","basis_admin",departments)
        self.assertEqual(response.status_code,200)
        report = response.json()
        self.assertEqual(len(report["projects"]),3)
        self.assertEqual(self.submit_share(data,report),204)
        source = LaborAllocationBatch.objects.get(batch_code__startswith="WB-COUNT-").sources.get()
        self.assertEqual(source.batch.coverage_snapshot["count_basis"]["department_ids"],sorted(departments))
        self.assertEqual([r.allocated_amount for r in source.allocations.all()], [400]*3)

    def test_confirmed_weights_classes_and_amounts(self):
        rows = self.rows("labor_reader")
        self.assertEqual(len(rows), 6)
        for label, group, method, weights, denominator, amounts in (
            ("场控","CONTROLLER","PROJECT_COUNT", ("1","1"), "2", ("600.00","600.00")),
            ("经理","DEPT_MANAGER","DEPT_PROJECT_COUNT", ("1","1"), "2", ("1000.00","1000.00")),
            ("主播","HOST","LIVE_TIME", ("90","270"), "360", ("300.00","900.00")),
        ):
            selected = [row for row in rows if row["employee_name"] == "样例"+label]
            self.assertEqual([row["project_name"] for row in selected], ["均摊甲品牌","均摊乙品牌"])
            for row, weight, amount in zip(selected, weights, amounts, strict=True):
                self.assertEqual((row["personnel_group_code"],row["method_code"],row["numerator"],
                    row["denominator"],row["allocated_amount"]), (group,method,weight+".000000",denominator+".000000",amount))

    def test_hidden_method_or_project_action_does_not_hide_authorized_weights(self):
        rows = self.rows("labor_weights")
        self.assertEqual(len(rows), 7)
        for row in rows:
            self.assertTrue({"project_name","personnel_group_code","method_code","allocated_amount"}.isdisjoint(row))
        manual, = [row for row in rows if row["employee_name"] == "样例外部管理"]
        self.assertIsNone(manual["numerator"])
        self.assertIsNone(manual["denominator"])

    def test_project_name_requires_field_on_both_resources(self):
        department = Department.objects.get(code="LB-LOCAL")
        for username, fields in (
            ("without_project_name", {"pm.project":{"id"}}),
            ("without_share_name", {"pm.labor_share":{"project_id","numerator","method_code"}}),
        ):
            create_operator(admin=self.admin, catalog=get_catalog(), username=username, password=PASSWORD,
                department=department, department_ids=(department.pk,), rights={"pm.project":"view","pm.labor_share":"view"},
                menus=("pm.labor_share",), read_fields=fields)
            sign_in(self.client, username, PASSWORD)
            rows = self.client.get(self.url).json()["results"]
            self.assertEqual(len(rows), 6)
            self.assertTrue(all("project_id" in row and "project_name" not in row for row in rows))
            self.client.logout()
