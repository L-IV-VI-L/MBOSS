"""薪资设置的组合筛选、任职边界、版本与原部门授权。"""
from datetime import date, timedelta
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

    def test_position_choices_follow_salary_scope_and_allow_keywords_without_a_catalog(self):
        """可查薪标的在职人员决定候选。旧档无目录编号时也能选全名或输入关键词。"""
        url = self.url+"position-names/"
        transfer_assignment(employment_id=self.second.pk, effective_on=self.today,
                            assignment=AssignmentDetails(self.dept.pk, "夜班主播", "REGULAR"))
        self.hire("同岗位员工", "W05", self.dept, 3)
        hire_employee(full_name="将来入职", employee_no="W06", hired_on=self.today+timedelta(days=1),
                      assignment=AssignmentDetails(self.dept.pk, "待入职岗位", "REGULAR"))
        past = hire_employee(full_name="已离职", employee_no="W07", hired_on=self.start,
                             assignment=AssignmentDetails(self.dept.pk, "离职前岗位", "REGULAR"))
        leave_employment(employment_id=past.pk, left_on=self.today-timedelta(days=1))
        hire_employee(full_name="其他部门员工", employee_no="W08", hired_on=self.start,
                      assignment=AssignmentDetails(self.other.pk, "其他部门专属岗位", "REGULAR"))
        self.assertFalse(self.client.get(self.url).json()["filters"]["position_options"])
        with patch("apps.hr.wage_settings_api.get_wage_standard_item_amount", side_effect=AssertionError):
            choices = self.client.get(url, {"department_id":self.dept.pk})
            self.assertEqual(choices.status_code, 200)
            self.assertIn("no-store", choices["Cache-Control"])
            self.assertEqual(set(choices.json()["results"]), {"主播", "夜班主播"})
        first_page = self.client.get(url, {"page_size":1}).json()
        second_page = self.client.get(url, {"page_size":1, "page":2}).json()
        self.assertEqual(first_page["count"], 2)
        self.assertNotEqual(first_page["results"], second_page["results"])
        for term, count in ((" 播 ", 3), ("夜班", 1), ("待入职岗位", 0), ("岗"*100, 0)):
            self.assertEqual(self.client.get(self.url, {"position_name":term}).json()["count"], count, term)
        for mode, expected in (("exact", 2), ("contains", 3)):
            found = self.client.get(self.url, {"position_name":"主播", "position_match":mode})
            self.assertEqual(found.json()["count"], expected)
        hire_employee(full_name="早期录入", employee_no="W09", hired_on=self.start,
                      assignment=AssignmentDetails(self.dept.pk, " 核对员", "REGULAR"))
        recorded = self.client.get(url).json()["results"]
        self.assertIn(" 核对员", recorded)
        exact = self.client.get(self.url, {"position_name":" 核对员", "position_match":"exact"}).json()
        self.assertEqual([row["employee_no"] for row in exact["results"]], ["W09"])
        for invalid in ({"position_match":"exact"}, {"position_match":"prefix", "position_name":"主播"}):
            self.assertEqual(self.client.get(self.url, invalid).status_code, 400)
        self.assertEqual(self.client.get("/api/hr/employees/", {"position_name":"播"}).json()["count"], 0)
        self.assertEqual(self.client.get(url, {"department_id":self.other.pk}).status_code, 403)
        self.assertEqual(self.client.get(url+"?department_id=1&department_id=2").status_code, 400)
        self.assertEqual(self.client.get(url, {"employment_state":"left"}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {"position_name":"岗"*129}).status_code, 400)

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
        self.assertEqual(self.client.get(self.url+"position-names/").json()["count"], 0)
        self.login("wageNameOnly", self.dept, {"hr.employee":{"full_name"}})
        data = self.client.get(self.url).json()
        self.assertFalse(data["filters"]["grade"] or data["filters"]["position_name"] or data["filters"]["department_id"])
        self.assertNotIn("employee_no", data["results"][0])
        self.assertEqual(self.client.get(self.url+"position-names/").status_code, 403)
        self.assertEqual(self.client.get(self.url, {"position_name":"主播", "position_match":"exact"}).status_code, 403)
        for query in ({"grade_min":"0"}, {"position_name":"主播"}, {"department_id":self.dept.pk}):
            self.assertEqual(self.client.get(self.url, query).status_code, 403)

    def test_social_bill_entry_requires_its_own_plain_field_and_checks_each_month_again(self):
        """列表中的工资经办资格与社保独立。跨部门调动月须逐段核对，账单在打开时才读取。"""
        job = hire_employee(full_name="跨部门核薪", employee_no="W-SOC", hired_on=date(2020, 12, 1),
                            assignment=AssignmentDetails(self.other.pk, "运营", "REGULAR"))
        transfer_assignment(employment_id=job.pk, effective_on=date(2020, 12, 15),
                            assignment=AssignmentDetails(self.dept.pk, "运营", "REGULAR"))
        def entry():
            return self.client.get(self.url, {"employee_name":"跨部门核薪"}).json()["results"][0]

        self.assertFalse(entry()["can_view_social_bill"])
        for name, allowed_fields, permitted in (("socialHidden", set(), False), ("socialViewer", {"bill"}, True)):
            create_operator(admin=self.admin, catalog=self.catalog, username=name, password=PASSWORD,
                department=self.dept, department_ids=(self.dept.pk,), menus=("hr.wage_standard",),
                rights={"hr.employee":"view", "hr.wage_standard":"view", "hr.social_bill":"view"},
                read_fields={"hr.social_bill":allowed_fields})
            sign_in(self.client, name)
            row = entry()
            self.assertEqual(row["can_view_social_bill"], permitted)
            self.assertNotIn("bill", row)
            url = f"/api/hr/employees/{row['id']}/social-bills/"
            self.assertEqual(self.client.get(url, {"month":"2020-12"}).status_code, 403)
            history = self.client.get(url, {"month":"2021-01"})
            self.assertEqual(history.status_code, 200 if permitted else 403)
            if permitted:
                self.assertEqual(history.json()["count"], 0)
                self.assertFalse(history.json()["can_create"])
