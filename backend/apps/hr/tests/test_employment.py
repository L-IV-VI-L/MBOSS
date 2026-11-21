"""验证花名册业务的日期边界、身份稳定和事务回滚。"""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature

from apps.hr.models import Assignment, Employee, Employment, Position, RecordStatus
from apps.hr.services.employment import (
    AssignmentDetails,
    get_roster,
    hire_employee,
    leave_employment,
    rehire_employee,
    transfer_assignment,
)
from apps.org.models import Department


class EmploymentServiceTests(TestCase):
    def setUp(self):
        self.department = Department.objects.create(code="hr-example", name="内容组")
        self.details = AssignmentDetails(
            department_id=self.department.pk,
            position_name="主播",
            employment_type_code=Assignment.EmploymentType.REGULAR,
            grade_code="P1",
        )

    def hire(self):
        return hire_employee(
            full_name=" 测试员工 ",
            employee_no=" H0001 ",
            hired_on=date(2026, 10, 1),
            assignment=self.details,
        )

    def test_first_hire_creates_identity_employment_and_assignment(self):
        employment = self.hire()
        employee = Employee.objects.get(pk=employment.employee_id)
        assignment = employment.assignments.get()

        self.assertEqual(employee.full_name, "测试员工")
        self.assertEqual(employee.latest_employment_id, employment.pk)
        self.assertEqual(employment.employee_no, "H0001")
        self.assertEqual(employment.episode_no, 1)
        self.assertEqual(assignment.valid_from, employment.hired_on)
        self.assertEqual(assignment.department_name_snapshot, "内容组")
        self.assertEqual(assignment.position_name, "主播")
        self.assertEqual(assignment.status_code, RecordStatus.CONFIRMED)

    def test_invalid_first_assignment_rolls_back_employee_and_work_number(self):
        with self.assertRaises(ValidationError):
            hire_employee(
                full_name="测试员工",
                employee_no="H0001",
                hired_on=date(2026, 10, 1),
                assignment=replace(self.details, employment_type_code="UNKNOWN"),
            )

        self.assertEqual(Employee.objects.count(), 0)
        self.assertEqual(Employment.objects.count(), 0)
        self.assertEqual(Assignment.objects.count(), 0)
        self.assertEqual(self.hire().employee_no, "H0001")

    def test_transfer_keeps_department_and_position_snapshots_at_boundary(self):
        employment = self.hire()
        self.department.name = "品牌组"
        self.department.save(update_fields=["name"])
        effective_on = date(2026, 10, 20)

        changed = transfer_assignment(
            employment_id=employment.pk,
            effective_on=effective_on,
            assignment=replace(self.details, position_name="场控"),
        )

        old = get_roster(as_of=date(2026, 10, 19)).get().effective_assignments[0]
        new = get_roster(as_of=effective_on).get().effective_assignments[0]
        self.assertEqual(old.valid_to, effective_on)
        self.assertEqual(
            (old.department_name_snapshot, old.position_name), ("内容组", "主播")
        )
        self.assertEqual(new.pk, changed.pk)
        self.assertEqual(
            (new.department_name_snapshot, new.position_name), ("品牌组", "场控")
        )

    def test_omitted_transfer_grade_uses_effective_assignment_instead_of_later_snapshot(self):
        employment = hire_employee(
            full_name="历史岗级", employee_no="H0011", hired_on=date(2026, 10, 1),
            assignment=replace(self.details, position_grade_level=0),
        )
        later = transfer_assignment(
            employment_id=employment.pk, effective_on=date(2026, 10, 20),
            assignment=replace(self.details, position_grade_level=3),
        )
        middle = transfer_assignment(
            employment_id=employment.pk, effective_on=date(2026, 10, 10), assignment=self.details,
        )
        cleared = transfer_assignment(
            employment_id=employment.pk, effective_on=date(2026, 10, 15),
            assignment=replace(self.details, position_grade_level=None),
        )
        self.assertEqual((middle.position_grade_level, later.position_grade_level, cleared.position_grade_level), (0, 3, None))
        self.assertEqual(list(employment.assignments.order_by("valid_from").values_list("position_grade_level", flat=True)),
                         [0, 0, None, 3])

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_grade_lifecycle_and_historical_roster(self):
        position = Position.objects.create(department=self.department, code="host", name="主播")
        params = {"department_id": self.department.pk, "position_id": position.pk, "employment_type_code": "REGULAR"}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            hire = {"full_name": "岗级联验", "hired_on": "2026-10-01", **params}
            for invalid in ("0", True, 1.5, 2**31, -(2**31) - 1):
                result = self.client.post("/api/preview/employees/", hire | {"position_grade_level": invalid}, content_type="application/json")
                self.assertEqual(result.status_code, 400)
            self.assertFalse(Employee.objects.exists())
            result = self.client.post("/api/preview/employees/", hire | {"position_grade_level": 0}, content_type="application/json")
            self.assertEqual(result.status_code, 201)
            first = result.json()
            base = f"/api/preview/employments/{first['id']}/"
            for day, grade_change in (
                ("2026-10-02", {}), ("2026-10-03", {"position_grade_level": None}),
                ("2026-10-04", {"position_grade_level": -2}),
            ):
                result = self.client.post(base + "transfer/", params | {"effective_on": day} | grade_change,
                                          content_type="application/json")
                self.assertEqual(result.status_code, 200)
            old = self.client.get("/api/preview/roster/", {"as_of": "2026-10-02", "grade_min": 0, "grade_max": 0})
            self.assertEqual(old.json()["items"][0]["position_grade_level"], 0)
            profile = self.client.get(f"/api/preview/employee-profiles/{first['employee_id']}/", {"employment_id": first["id"]})
            self.assertEqual([row["position_grade_level"] for row in profile.json()["assignments"]], [-2, None, 0, 0])
            result = self.client.post(base + "leave/", {"left_on": "2026-10-05"}, content_type="application/json")
            self.assertEqual(result.status_code, 200)
            rehire_url = f"/api/preview/employees/{first['employee_id']}/rehire/"
            result = self.client.post(rehire_url, params | {"hired_on": "2026-10-06"}, content_type="application/json")
            self.assertEqual(result.status_code, 201)
            second = Employment.objects.get(pk=result.json()["id"])
            self.assertIsNone(second.assignments.get().position_grade_level)
            self.assertNotEqual(second.employee_no, first["employee_no"])
            leave_employment(employment_id=second.pk, left_on=date(2026, 10, 7))
            result = self.client.post(rehire_url, params | {"hired_on": "2026-10-08", "position_grade_level": 0},
                                      content_type="application/json")
            self.assertEqual(result.status_code, 201)
            self.assertEqual(Assignment.objects.get(employment_id=result.json()["id"]).position_grade_level, 0)

    def test_failed_transfer_keeps_original_open_assignment(self):
        employment = self.hire()
        original = employment.assignments.get()

        with self.assertRaises(ValidationError):
            transfer_assignment(
                employment_id=employment.pk,
                effective_on=date(2026, 10, 20),
                assignment=replace(self.details, department_id=self.department.pk + 999),
            )
        with self.assertRaises(ValidationError):
            transfer_assignment(
                employment_id=employment.pk,
                effective_on=employment.hired_on,
                assignment=self.details,
            )

        original.refresh_from_db()
        self.assertIsNone(original.valid_to)
        self.assertEqual(employment.assignments.count(), 1)

    def test_historical_transfer_stops_at_recorded_end_of_employment(self):
        employment = self.hire()
        # 模拟历史导入已保留离职日、尚未关闭任职区间的数据。
        Employment.objects.filter(pk=employment.pk).update(left_on=date(2026, 10, 12))

        changed = transfer_assignment(
            employment_id=employment.pk,
            effective_on=date(2026, 10, 9),
            assignment=replace(self.details, position_name="场控"),
        )

        self.assertEqual(changed.valid_to, date(2026, 10, 13))
        self.assertEqual(get_roster(as_of=date(2026, 10, 12)).get().pk, employment.pk)
        self.assertFalse(get_roster(as_of=date(2026, 10, 13)).exists())

    def test_leave_uses_last_working_day_and_rehire_preserves_identity(self):
        original = self.hire()
        departure = date(2026, 10, 12)
        leave_employment(employment_id=original.pk, left_on=departure)

        original.refresh_from_db()
        self.assertEqual(original.left_on, departure)
        self.assertEqual(original.assignments.get().valid_to, date(2026, 10, 13))
        self.assertEqual(get_roster(as_of=departure).get().pk, original.pk)
        self.assertFalse(get_roster(as_of=date(2026, 10, 13)).exists())
        self.assertEqual(Employee.objects.get().latest_employment_id, original.pk)

        with self.assertRaises(ValidationError):
            rehire_employee(
                employee_id=original.employee_id,
                employee_no="H0002",
                hired_on=departure,
                assignment=self.details,
            )
        with self.assertRaises(ValidationError):
            hire_employee(
                full_name="另一位测试员工",
                employee_no=original.employee_no,
                hired_on=date(2026, 10, 13),
                assignment=self.details,
            )

        new = rehire_employee(
            employee_id=original.employee_id,
            employee_no="H0002",
            hired_on=date(2026, 10, 13),
            assignment=self.details,
        )
        self.assertEqual(new.employee_id, original.employee_id)
        self.assertEqual(new.episode_no, 2)
        self.assertNotEqual(new.employee_no, original.employee_no)
        self.assertEqual(Employee.objects.get().latest_employment_id, new.pk)
        self.assertEqual(get_roster(as_of=date(2026, 10, 13)).get().pk, new.pk)

    def test_future_confirmed_assignment_prevents_inconsistent_departure(self):
        employment = self.hire()
        future = transfer_assignment(
            employment_id=employment.pk,
            effective_on=date(2026, 10, 20),
            assignment=self.details,
        )

        with self.assertRaises(ValidationError):
            leave_employment(employment_id=employment.pk, left_on=date(2026, 10, 15))

        employment.refresh_from_db()
        self.assertIsNone(employment.left_on)
        first = employment.assignments.get(valid_from=employment.hired_on)
        later = get_roster(as_of=future.valid_from).get().effective_assignments[0]
        self.assertEqual(first.valid_to, future.valid_from)
        self.assertEqual(later.pk, future.pk)

    def test_draft_employment_retains_sequence_without_entering_roster(self):
        original = self.hire()
        leave_employment(employment_id=original.pk, left_on=date(2026, 10, 12))
        draft = Employment.objects.create(
            employee_id=original.employee_id,
            episode_no=2,
            employee_no="H0002",
            hired_on=date(2026, 10, 13),
        )
        self.assertFalse(get_roster(as_of=draft.hired_on).exists())

        replacement = rehire_employee(
            employee_id=original.employee_id,
            employee_no="H0003",
            hired_on=draft.hired_on,
            assignment=self.details,
        )
        self.assertEqual(replacement.episode_no, 3)
        draft.refresh_from_db()
        self.assertEqual(draft.status_code, RecordStatus.DRAFT)


class ConcurrentRehireTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_rehires_accept_only_one_active_employment(self):
        assignment = AssignmentDetails(None, "主播", Assignment.EmploymentType.REGULAR)
        original = hire_employee(
            full_name="测试员工",
            employee_no="C0001",
            hired_on=date(2026, 10, 1),
            assignment=assignment,
        )
        leave_employment(employment_id=original.pk, left_on=date(2026, 10, 12))
        started = Barrier(2)

        def rehire(employee_no):
            close_old_connections()
            try:
                started.wait(timeout=10)
                return rehire_employee(
                    employee_id=original.employee_id,
                    employee_no=employee_no,
                    hired_on=date(2026, 10, 13),
                    assignment=assignment,
                ).pk
            except ValidationError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(rehire, ("C0002", "C0003")))

        self.assertEqual(outcomes.count(None), 1)
        accepted = next(outcome for outcome in outcomes if outcome is not None)
        employee = Employee.objects.get(pk=original.employee_id)
        self.assertEqual(employee.latest_employment_id, accepted)
        self.assertEqual(employee.employments.count(), 2)
