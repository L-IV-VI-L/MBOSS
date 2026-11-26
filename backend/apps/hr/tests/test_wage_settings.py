"""薪资设置的组合筛选、任职边界、版本与原部门授权。"""
from datetime import timedelta
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.hr.services.payroll_inputs import confirm_wage_standard, record_wage_standard
from apps.hr.services.wage_entry import save_wage_entry
from apps.org.models import Department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WageSettingsTests(TestCase):
    url = "/api/hr/wage-settings/"

    def setUp(self):
        self.admin = User.objects.create_superuser("wageSettingsAdmin", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="W1", name="运营")
        self.other = Department.objects.create(code="W2", name="其他")
        self.today = timezone.localdate()
        self.start = self.today - timedelta(days=30)
        self.job = self.hire("甲主播", "W01", self.dept, 0)
        self.second = self.hire("乙主播", "W02", self.dept, None)
        self.hire("外部主播", "W03", self.other, 0)
        self.client = Client()
        self.login("wageList", self.dept)

    def hire(self, name, code, dept, grade):
        return hire_employee(full_name=name, employee_no=code, hired_on=self.start,
            assignment=AssignmentDetails(dept.pk, "主播", "REGULAR", position_grade_level=grade))

    def login(self, name, dept, fields=None):
        create_operator(admin=self.admin, catalog=self.catalog, username=name, password=PASSWORD,
            department=dept, department_ids=(dept.pk,), menus=("hr.wage_standard",),
            rights={"hr.employee":"view", "hr.department":"view", "hr.wage_standard":"view"}, read_fields=fields)
        sign_in(self.client, name)

    def standard(self, day, amount, *, prior=None, confirm=True):
        row = save_wage_entry(self.job, amounts={"BASIC":amount,"MEAL":"2.01"}, start=day, end=None,
            predecessor=prior, reason="调整" if prior else None, key="test-"+str(day), actor_id=self.admin.pk)
        if confirm:
            confirm_wage_standard(row.pk, actor_id=self.admin.pk)
        return row

    def test_filters_apply_before_paging_including_zero_grade_and_old_job_name(self):
        conditions = {"employee_name":"主", "department_id":self.dept.pk, "position_name":"播",
                      "grade_min":"0", "grade_max":"0", "page_size":1}
        response = self.client.get(self.url, conditions)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.json()["count"], 1)
        row = response.json()["results"][0]
        self.assertEqual((row["full_name"],row["position_grade_level"],row["standard"]), ("甲主播",0,None))
        self.assertEqual(self.client.get(self.url, {"page_size":1,"page":2}).json()["results"][0]["full_name"], "乙主播")
        self.assertEqual(self.client.get(self.url, {"department_id":self.other.pk}).status_code, 403)
        for query in ("?grade_min=2&grade_max=1", "?grade_min=0&grade_min=1", "?unexpected=1"):
            self.assertEqual(self.client.get(self.url+query).status_code, 400)

    def test_list_matches_active_version_in_detail_excludes_future_and_drafts(self):
        original = self.standard(self.start, "100.05")
        successor = self.standard(self.today, "200.12", prior=original.pk, confirm=False)
        def summary():
            return self.client.get(self.url, {"employee_name":"甲主播"}).json()["results"][0]["standard"]
        self.assertEqual(summary()["amount"], "102.06")
        confirm_wage_standard(successor.pk, actor_id=self.admin.pk)
        self.standard(self.today + timedelta(days=1), "300.19", prior=successor.pk)
        url = f"/api/hr/employees/{self.job.assignments.get().pk}/wage-standards/"
        self.assertEqual(summary()["version"], self.client.get(url).json()["active"]["version"])
        self.assertEqual(summary()["amount"], "202.13")

    def test_current_department_cannot_decrypt_prior_department_standard(self):
        self.standard(self.start, "1234")
        transfer_assignment(employment_id=self.job.pk, effective_on=self.today,
            assignment=AssignmentDetails(self.other.pk, "运营", "REGULAR"))
        self.assertEqual(self.client.get(self.url, {"employee_name":"甲"}).json()["count"], 0)
        self.login("wageDest", self.other)
        with patch("apps.hr.wage_settings_api.get_wage_standard_item_amount", side_effect=AssertionError):
            row = self.client.get(self.url, {"employee_name":"甲"}).json()["results"][0]
            self.assertIsNone(row["standard"])

    def test_legacy_employee_standard_and_zero_amount(self):
        original = record_wage_standard(employee_id=self.job.employee_id, valid_from=self.start,
            items=[{"item_code":"BASE", "item_name_snapshot":"底薪", "amount":"0.00",
                    "attendance_policy_code":"PRORATE"}], source_system_code="LEGACY",
            source_record_key="old-wage-1", source_version_key="1")
        confirm_wage_standard(original.pk, actor_id=self.admin.pk)
        row = self.client.get(self.url, {"employee_name":"甲"}).json()["results"][0]
        self.assertEqual(row["standard"], {"version":original.version_no, "start":str(self.start), "amount":"0.00"})

    def test_rehire_shows_current_assignment_only_and_does_not_adopt_old_job_standard(self):
        self.standard(self.start, "1200.40")
        leave_employment(employment_id=self.job.pk, left_on=self.today-timedelta(days=2), leave_reason="离职")
        self.assertEqual(self.client.get(self.url, {"employee_name":"甲"}).json()["count"], 0)
        job = rehire_employee(employee_id=self.job.employee_id, employee_no="W04", hired_on=self.today,
                              assignment=AssignmentDetails(self.dept.pk, "运营", "REGULAR"))
        rows = self.client.get(self.url, {"employee_name":"甲"}).json()["results"]
        self.assertEqual([(r["id"], r["employee_no"], r["standard"]) for r in rows],
                         [(job.assignments.get().pk, "W04", None)])

    def test_hidden_wages_and_hidden_filters(self):
        self.login("wageHidden", self.dept, {"hr.wage_standard":set()})
        self.assertEqual(self.client.get(self.url).json()["count"], 0)
        self.login("wageNameOnly", self.dept, {"hr.employee":{"full_name"}})
        data = self.client.get(self.url).json()
        self.assertFalse(data["filters"]["grade"] or data["filters"]["position_name"] or data["filters"]["department_id"])
        self.assertNotIn("employee_no", data["results"][0])
        for query in ({"grade_min":"0"}, {"position_name":"主播"}, {"department_id":self.dept.pk}):
            self.assertEqual(self.client.get(self.url, query).status_code, 403)
