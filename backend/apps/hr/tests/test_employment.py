"""验证花名册业务的日期边界、身份稳定和事务回滚。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature

from apps.hr.models import Assignment, Employee, Employment, RecordStatus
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
