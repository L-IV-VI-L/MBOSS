"""验证正式 HR 月出勤草稿、历史归属、字段裁剪及工资采用前的版本边界。"""
from datetime import date
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, AttendanceMonth
from apps.hr.services.attendance import AttendanceEvidenceInput, AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, transfer_assignment
from apps.org.models import Department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


URL = "/api/hr/attendance-months/"
RESOURCE = "hr.attendance_month"


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class AttendanceWorkbenchTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("att-admin", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.enter(self.root)
        self.first = Department.objects.create(code="at1", name="运营")
        self.second = Department.objects.create(code="at2", name="制作")
        self.job = hire_employee(full_name="合成出勤", employee_no="ATT001", hired_on=date(2026, 10, 1),
                                 assignment=AssignmentDetails(self.first.pk, "主播", Assignment.EmploymentType.REGULAR))
        self.assignment = self.job.assignments.get()
        self.form = {"assignment_id": self.assignment.pk, "period_month": "2026-11-01", "unit_code": "DAY",
                     "required_units": "20", "source_reference": "考勤签字单十一月"}

    def enter(self, user):
        self.assertEqual(sign_in(self.client, user.username).status_code, 200)

    def post(self, path, fields, expected=204):
        response = submit(self.client, path, fields)
        self.assertEqual(response.status_code, expected, response.content)

    def test_payroll_workspace_uses_frozen_month_and_department(self):
        """月中调岗留下无唯一归属的出勤；部门汇总、待确认入口、历史原单须同范围。"""
        transfer_assignment(employment_id=self.job.pk, effective_on=date(2026, 11, 15),
                            assignment=AssignmentDetails(self.second.pk, "主播", Assignment.EmploymentType.REGULAR))
        december_job = self.job.assignments.get(department=self.second)
        for month, job in (("2026-10", self.assignment), ("2026-11", self.assignment), ("2026-12", december_job)):
            self.post(URL, {**self.form, "assignment_id": job.pk, "period_month": month+"-01", "credited_units": "18"})
        workspace = "/api/hr/payroll-workspace/attendance/"
        for month, department, count in (
            ("2026-10", self.first, 1), ("2026-10", self.second, 0),
            ("2026-11", self.first, 0), ("2026-11", self.second, 0), ("2026-12", self.second, 1),
        ):
            query = {"period_month": month, "workspace_department": department.pk}
            totals = self.client.get(workspace, query).json()
            self.assertEqual((totals["count"], totals["pending"]), (count, count))
            self.assertEqual(self.client.get(URL, {**query, "work_state":"pending_confirmation"}).json()["count"], count)
        self.assertEqual(self.client.get(workspace, {"period_month":"2026-11"}).json()["count"], 1)
        self.enter(self.operator(self.first, "workspace-hr"))
        foreign = {"period_month":"2026-12", "workspace_department":self.second.pk}
        self.assertEqual(self.client.get(workspace, foreign).status_code, 403)
        self.assertEqual(self.client.get(URL, foreign).status_code, 403)
        self.assertEqual(self.client.get("/api/hr/payroll-workspace/results/", {"period_month":"2026-10"}).status_code, 403)

    def operator(self, dept, name, read=None):
        return create_operator(admin=self.root, catalog=self.catalog, username=name, password=PASSWORD, department=dept,
            department_ids=(dept.pk,), rights={"hr.employee": "view", RESOURCE: "view create revise confirm"},
            menus={RESOURCE}, read_fields=None if read is None else {RESOURCE: read})

    def test_register_incomplete_then_credit_zero_and_correct_preserving_old_confirmed_version(self):
        self.post(URL, self.form)
        self.post(URL, self.form)
        first = AttendanceMonth.objects.get()
        self.assertEqual(first.status_code, "INCOMPLETE")
        self.post(f"{URL}{first.pk}/confirm/", {}, 400)
        revision = {"unit_code": "DAY", "required_units": "20", "credited_units": "0",
                    "source_reference": "当期核对单", "adjustment_reason": "补入实际出勤"}
        self.post(f"{URL}{first.pk}/revise/", revision)
        self.post(f"{URL}{first.pk}/revise/", revision)
        self.post(f"{URL}{first.pk}/revise/", {**revision, "credited_units": "7"}, 400)
        current = AttendanceMonth.objects.get(supersedes=first)
        self.post(f"{URL}{current.pk}/confirm/", {})
        self.post(f"{URL}{current.pk}/confirm/", {})
        self.post(f"{URL}{current.pk}/revise/", {**revision, "credited_units": "2", "adjustment_reason": "核定补班"})
        current.refresh_from_db()
        self.assertEqual((current.status_code, current.credited_units), ("CONFIRMED", 0))
        self.assertEqual(AttendanceMonth.objects.get(supersedes=current).credited_units, 2)
        self.assertEqual(self.client.get(URL, {"period_month": "2026-11"}).json()["count"], 3)
        self.assertEqual(self.client.get(URL, {"period_month": "2026-10"}).json()["count"], 0)
        self.assertEqual(self.client.get(URL, {"period_month": "2026-13"}).status_code, 400)

    def test_hour_and_session_units_keep_legacy_evidence_on_revision(self):
        self.post(URL, {**self.form, "unit_code": "HOUR", "required_units": "125.5", "credited_units": "120.25"})
        hour = AttendanceMonth.objects.get()
        self.post(f"{URL}{hour.pk}/confirm/", {})
        switched = {"unit_code": "DAY", "required_units": "20", "source_reference": "改按日核定", "adjustment_reason": "重新核定单位"}
        self.post(f"{URL}{hour.pk}/revise/", switched, 400)
        self.post(f"{URL}{hour.pk}/revise/", {**switched, "credited_units": "19.25"})
        old = record_attendance_month(employee_id=self.job.employee_id, employment_id=self.job.pk,
            period_month=date(2026, 10, 1), unit_code="SESSION", required_units="10", credited_units="8",
            source=AttendanceSource("IMPORT", "导入十月", "1"), evidence=[AttendanceEvidenceInput(
                date(2026, 10, 10), AttendanceSource("IMPORT", "签到表", "1"), credited_units="1",
                conversion_rule_snapshot="人工核定为一场")], confirm=True)
        change = {"required_units": "11", "source_reference": "复核单", "adjustment_reason": "补一场"}
        self.post(f"{URL}{old.pk}/revise/", {**change, "unit_code": "DAY"}, 400)
        self.post(f"{URL}{old.pk}/revise/", {**change, "unit_code": "SESSION"})
        corrected = AttendanceMonth.objects.get(supersedes=old)
        self.assertEqual(corrected.evidence.get().source_record_key, "签到表")
        self.assertEqual((corrected.credited_units, corrected.department_id), (8, self.first.pk))

    def test_find_monthly_work_by_name_number_and_current_progress(self):
        self.post(URL, self.form)
        other = hire_employee(full_name="合成出勤二", employee_no="ATT002", hired_on=date(2026, 10, 1),
            assignment=AssignmentDetails(self.second.pk, "场控", Assignment.EmploymentType.REGULAR))
        self.post(URL, {**self.form, "assignment_id": other.assignments.get().pk})
        # 未匹配任用的旧导入保留在历史中，须在来源侧核定任用后才可办理。
        from apps.hr.models import Employee
        legacy = Employee.objects.create(full_name="旧导入出勤")
        record_attendance_month(employee_id=legacy.pk, period_month=date(2026, 11, 1),
            source=AttendanceSource("IMPORT", "缺少任用", "1"))

        def search(**params):
            response = self.client.get(URL, {"period_month": "2026-11", **params})
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        first = AttendanceMonth.objects.get(employment=self.job)
        self.assertEqual(search(employee_name="旧导入")["count"], 1)
        self.assertEqual(search(employee_name="旧导入", work_state="pending_actual")["count"], 0)
        self.assertEqual(search(employee_name="出勤", work_state="pending_actual", page_size="1")["count"], 2)
        self.enter(self.operator(self.first, "attendance-clerk"))
        self.assertEqual(search(employee_name="出勤", work_state="pending_actual")["count"], 1)
        self.assertEqual(search(employee_no="ATT00")["count"], 0)
        self.assertEqual(search(employee_no="ATT002")["count"], 0)
        self.post(f"{URL}{first.pk}/revise/", {
            "unit_code": "DAY", "required_units": "20", "credited_units": "0",
            "source_reference": "签字单", "adjustment_reason": "核实本月实际为零",
        })
        self.assertEqual(search(employee_no="ATT001", work_state="pending_actual")["count"], 0)
        current, = search(employee_name="出勤", work_state="pending_confirmation")["results"]
        self.post(f"{URL}{current['id']}/confirm/", {})
        self.assertEqual(search(work_state="pending_confirmation")["count"], 0)
        self.assertEqual(search(employee_no=" ATT001 ")["count"], 2)
        for params in ({"employee_name": " "}, {"employee_no": "x"*129}, {"work_state": "unknown"}):
            self.assertEqual(self.client.get(URL, params).status_code, 400)
        self.assertEqual(self.client.get(URL+"assignments/", {"period_month":"2026-11", "employee_no":"ATT001"}).status_code, 400)
        self.enter(self.operator(self.first, "only-number", {"period_month", "employee_no"}))
        limited = search(employee_no="ATT001")
        self.assertEqual(set(limited["filter_fields"]), {"employee_no", "period_month"})
        for params in ({"employee_name": "出勤"}, {"work_state": "pending_actual"}):
            self.assertEqual(self.client.get(URL, params).status_code, 403)

    def test_transfer_month_scopes_for_existing_and_migrated_versions(self):
        transfer_assignment(employment_id=self.job.pk, effective_on=date(2026, 11, 15),
            assignment=AssignmentDetails(self.second.pk, "主播", Assignment.EmploymentType.REGULAR))
        second_job = self.job.assignments.get(department=self.second)
        self.post(URL, {**self.form, "period_month": "2026-10-01"})
        self.post(URL, self.form)
        self.post(URL, {**self.form, "assignment_id": second_job.pk, "period_month": "2026-12-01"})
        unassigned = record_attendance_month(employee_id=self.job.employee_id, period_month=date(2026, 12, 1),
            source=AttendanceSource("IMPORT", "待匹配旧单", "1"))
        rows = AttendanceMonth.objects.filter(employment=self.job).order_by("period_month")
        self.assertEqual(list(rows.values_list("department_id", flat=True)), [self.first.pk, None, self.second.pk])
        # 对同一批历史月份复演升级：已调岗员工的十月记录仍归十月部门，十一月从严留空。
        rows.update(department_id=None)
        backfill = import_module("apps.hr.migrations.0013_attendance_department").backfill
        backfill(apps, SimpleNamespace(connection=connection))
        unassigned.refresh_from_db()
        self.assertIsNone(unassigned.department_id)
        self.assertEqual(list(rows.values_list("department_id", flat=True)), [self.first.pk, None, self.second.pk])
        past, cross, future = rows
        self.enter(self.operator(self.first, "old-hr"))
        self.assertEqual([r["id"] for r in self.client.get(URL).json()["results"]], [past.pk])
        self.post(URL, self.form, 403)
        self.post(f"{URL}{cross.pk}/confirm/", {}, 403)
        self.post(f"{URL}{future.pk}/confirm/", {}, 403)
        self.enter(self.operator(self.second, "new-hr"))
        self.assertEqual([r["id"] for r in self.client.get(URL).json()["results"]], [future.pk])

    def test_hidden_units_block_blind_confirmation(self):
        self.post(URL, {**self.form, "credited_units": "18"})
        record = AttendanceMonth.objects.get()
        reader = self.operator(self.first, "att-limited", {"status_code", "required_units"})
        self.enter(reader)
        row, = self.client.get(URL).json()["results"]
        self.assertNotIn("credited_units", row)
        self.assertNotIn("employee_name", row)
        self.assertNotIn("confirm", row["actions"])
        self.post(f"{URL}{record.pk}/confirm/", {}, 403)
        self.assertEqual(self.client.get(URL, {"period_month": "2026-11"}).status_code, 403)

    def test_upload_preview_requires_attendance_fields_and_keeps_payroll_untouched(self):
        from apps.hr.models import PayrollRecord
        from .attendance_file_samples import source_examples
        endpoint = URL + "file-preview/"
        daily, grouped = source_examples("ATT001")
        self.post(URL, {**self.form, "credited_units": "18"})
        current = AttendanceMonth.objects.get()
        self.enter(self.operator(self.first, "file-hr"))
        self.assertTrue(self.client.get(URL).json()["preview_file"])
        for data, fields in ((daily, 1), (grouped, 2), (daily, 1)):
            response = submit(self.client, endpoint, {"workbook_data": data})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(len(response.json()["day_fields"]), fields)
            self.assertIn("no-store", response["Cache-Control"])
        current.refresh_from_db()
        self.assertEqual((AttendanceMonth.objects.count(), current.credited_units, current.status_code), (1, 18, "DRAFT"))
        self.assertFalse(PayrollRecord.objects.exists())
        for actor in (self.operator(self.first, "hidden-file", {"employee_no", "period_month"}),
                      create_operator(admin=self.root, catalog=self.catalog, username="view-file", password=PASSWORD,
                                      department=self.first, department_ids=(self.first.pk,),
                                      rights={RESOURCE: "view"}, menus={RESOURCE})):
            self.enter(actor)
            self.assertFalse(self.client.get(URL).json()["preview_file"])
            self.post(endpoint, {"workbook_data": daily}, 403)

    def test_historical_picker_scopes_transferred_and_departed_assignments(self):
        """跨部门月份及已离职后的月份不出现；可在任职当月找到旧任职并按字段裁剪。"""
        transfer_assignment(employment_id=self.job.pk, effective_on=date(2026, 11, 15),
            assignment=AssignmentDetails(self.second.pk, "主播", Assignment.EmploymentType.REGULAR))
        leave_employment(employment_id=self.job.pk, left_on=date(2026, 12, 18))
        picker = URL + "assignments/"
        dates = {"hired_on", "left_on", "effective_on"}
        for name, readable in (("with-dates", dates | {"employee_no"}), ("no-dates", {"full_name"})):
            user = create_operator(admin=self.root, catalog=self.catalog, username=name, password=PASSWORD,
                department=self.first, department_ids=(self.first.pk,),
                rights={"hr.employee": "view", RESOURCE: "view create"}, menus={RESOURCE},
                read_fields={"hr.employee": readable})
            self.enter(user)
            response = self.client.get(picker, {"period_month": "2026-10"})
            if name == "no-dates":
                self.assertEqual(response.status_code, 403)
            else:
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["results"], [
                    {"id": self.assignment.pk, "employee_no": "ATT001", "effective_on": "2026-10-01"}])
                for month in ("2026-11", "2026-12", "2027-01"):
                    self.assertEqual(self.client.get(picker, {"period_month": month}).json()["count"], 0)
            self.enter(self.root)
        november = self.client.get(picker, {"period_month": "2026-11"}).json()["results"]
        self.assertEqual([(row["effective_on"], row["position_name"]) for row in november],
                         [("2026-10-01", "主播"), ("2026-11-15", "主播")])
        self.assertEqual(self.client.get(picker, {"period_month": "2026-12"}).json()["count"], 1)
        self.assertEqual(self.client.get(picker, {"period_month": "2027-01"}).json()["count"], 0)

    def test_confirmation_uses_employee_lock_before_attendance_write(self):
        """与导入或工资同时确认时，入口若提前锁出勤行会产生反向等待。"""
        self.post(URL, {**self.form, "credited_units": "18"})
        row = AttendanceMonth.objects.get()
        with CaptureQueriesContext(connection) as queries:
            self.post(f"{URL}{row.pk}/confirm/", {})
        statements = [query["sql"].upper() for query in queries]
        employee_lock = next(i for i, sql in enumerate(statements) if "FROM `HR_EMPLOYEE`" in sql and "FOR UPDATE" in sql)
        attendance_write = next(i for i, sql in enumerate(statements) if sql.startswith("UPDATE `HR_ATTENDANCE_MONTH`"))
        self.assertLess(employee_lock, attendance_write)
        self.assertFalse(any("FROM `HR_ATTENDANCE_MONTH`" in sql and "FOR UPDATE" in sql
                             for sql in statements[:employee_lock]))
