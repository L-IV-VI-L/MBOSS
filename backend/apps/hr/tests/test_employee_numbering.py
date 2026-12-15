"""验证员工工号唯一、任职快照和取号事务。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature

from apps.hr.models import Assignment, Employee, Employment, RecordStatus
from apps.hr.services.employee_numbers import change_employee_number, number_base
from apps.hr.services.employment import (
    AssignmentDetails,
    hire_employee,
    leave_employment,
    rehire_employee,
    transfer_assignment,
)
from apps.hr.services.positions import create_position
from apps.org.models import Department
from apps.org.services.departments import create_department


class EmployeeNumberingTests(TestCase):
    def setUp(self):
        self.department = Department.objects.create(code="live-ops", name="直播运营")
        self.position = create_position(department_id=self.department.pk, code="host", name="主播")
        self.details = AssignmentDetails(
            department_id=self.department.pk,
            position_id=self.position.pk,
            employment_type_code=Assignment.EmploymentType.REGULAR,
        )
        self.hired_on = date(2026, 10, 1)

    def hire(self, *, assignment=None, employee_no=None):
        return hire_employee(
            full_name="测试员工",
            employee_no=employee_no,
            hired_on=self.hired_on,
            assignment=assignment or self.details,
        )

    def test_position_code_is_unique_within_department_and_normalized(self):
        other_department = Department.objects.create(code="content", name="内容运营")
        self.assertEqual(self.position.code, "HOST")
        with self.assertRaisesMessage(ValidationError, "该部门已使用此岗位编码"):
            create_position(department_id=self.department.pk, code=" HOST ", name="内容主播")
        with self.assertRaisesMessage(ValidationError, "岗位编码只允许"):
            create_position(department_id=self.department.pk, code="HOST.LEAD", name="主播组长")

        other_position = create_position(
            department_id=other_department.pk, code="host", name="内容主播"
        )
        separate_assignment = replace(
            self.details, department_id=other_department.pk, position_id=other_position.pk
        )
        self.assertEqual(self.hire().employee_no, "jgcsyg20261001")
        self.assertEqual(self.hire().employee_no, "jgcsyg20261001-02")
        self.assertEqual(self.hire(assignment=separate_assignment).employee_no, "jgcsyg20261001-03")

    def test_legacy_occupied_range_and_invalid_grade_do_not_reuse_or_consume_codes(self):
        Department.objects.bulk_create([Department(code=f"d{i:04d}", name=f"原部门{i}") for i in range(1, 51)])
        department = create_department(name="新部门")
        self.assertEqual(department.code, "D0051")
        with self.assertRaises(ValidationError):
            create_position(department_id=department.pk, name="主播", default_grade_level="未知")
        self.assertEqual(create_position(department_id=department.pk, name="主播").code, "P0001")

    def test_historical_numbers_are_skipped_including_void_records(self):
        old_employee = Employee.objects.create(full_name="历史测试员工")
        Employment.objects.create(
            employee=old_employee,
            episode_no=1,
            employee_no="jgcsyg20261001",
            hired_on=self.hired_on,
            status_code=RecordStatus.VOID,
        )
        legacy_assignment = replace(self.details, position_id=None, position_name="历史主播")
        legacy = self.hire(assignment=legacy_assignment, employee_no="jgcsyg20261001-02")
        self.assertIsNone(legacy.assignments.get().position_id)
        self.assertEqual(self.hire().employee_no, "jgcsyg20261001-03")
        self.position.refresh_from_db()
        self.assertEqual(self.position.last_employee_sequence, 0)

    def test_old_position_sequences_are_preserved_and_do_not_affect_numbers(self):
        department = Department.objects.create(code="d" * 64, name="编码长度测试部门")
        position = create_position(department_id=department.pk, code="p" * 32, name="岗位")
        position.last_employee_sequence = 9999
        position.save(update_fields=["last_employee_sequence"])
        details = replace(self.details, department_id=department.pk, position_id=position.pk)
        self.assertEqual(self.hire(assignment=details).employee_no, "jgcsyg20261001")
        position.refresh_from_db()
        self.assertEqual(position.last_employee_sequence, 9999)

    def test_initials_surnames_and_retired_number(self):
        for name, initials in (("张三", "zs"), ("单小明", "sxm"), ("李 娜", "ln"), ("Lily Zhang", "lz")):
            self.assertEqual(number_base(name, "2026-12-15"), f"jg{initials}20261215")
        # 使用历史日期，不依赖本机今天是否晚于测试排期。
        self.hired_on = date(2023, 1, 1)
        first = self.hire()
        change_employee_number(employment_id=first.pk, employee_no="000018")
        self.assertEqual(self.hire().employee_no, "jgcsyg20230101-02")
        with self.assertRaises(ValidationError):
            change_employee_number(employment_id=first.pk, employee_no=first.employee_no)
        first.refresh_from_db()
        self.assertEqual(first.employee_no, "000018")
        self.assertEqual(first.number_changes.get().previous_no, "jgcsyg20230101")

    def test_hire_rejects_missing_inconsistent_or_inactive_selection(self):
        other_department = Department.objects.create(code="sales", name="销售")
        for details, error_field in (
            (replace(self.details, position_id=None), "position_id"),
            (replace(self.details, department_id=other_department.pk), "position_id"),
            (replace(self.details, position_name="自填名称"), "position_name"),
        ):
            with self.subTest(error_field=error_field), self.assertRaises(ValidationError) as error:
                self.hire(assignment=details)
            self.assertIn(error_field, error.exception.message_dict)
        with self.assertRaisesMessage(ValidationError, "选择岗位后由系统生成工号"):
            self.hire(employee_no="MANUAL")

        self.position.is_active = False
        self.position.save(update_fields=["is_active"])
        with self.assertRaisesMessage(ValidationError, "请选择该部门下启用的岗位"):
            self.hire()
        self.department.is_active = False
        self.department.save(update_fields=["is_active"])
        with self.assertRaisesMessage(ValidationError, "请选择启用的部门"):
            self.hire()
        with self.assertRaisesMessage(ValidationError, "请选择启用的部门"):
            create_position(department_id=self.department.pk, code="lead", name="组长")
        self.assertFalse(Employee.objects.exists())

    def test_invalid_assignment_rolls_back_number_and_employee(self):
        with self.assertRaises(ValidationError):
            self.hire(assignment=replace(self.details, employment_type_code="UNKNOWN"))

        self.assertFalse(Employee.objects.exists())
        self.assertFalse(Employment.objects.exists())
        self.assertFalse(Assignment.objects.exists())
        self.position.refresh_from_db()
        self.assertEqual(self.position.last_employee_sequence, 0)
        self.assertEqual(self.hire().employee_no, "jgcsyg20261001")

    def test_transfer_keeps_number_and_rehire_allocates_a_new_one(self):
        original = self.hire()
        self.position.name = "品牌主播"
        self.position.save(update_fields=["name"])
        next_position = create_position(
            department_id=self.department.pk, code="stage", name="场控"
        )
        next_details = replace(self.details, position_id=next_position.pk)
        moved = transfer_assignment(
            employment_id=original.pk,
            effective_on=date(2026, 10, 5),
            assignment=next_details,
        )
        first = original.assignments.get(valid_from=self.hired_on)
        self.assertEqual((first.position_id, first.position_name), (self.position.pk, "主播"))
        self.assertEqual((moved.position_id, moved.position_name), (next_position.pk, "场控"))
        original.refresh_from_db()
        next_position.refresh_from_db()
        self.assertEqual(original.employee_no, "jgcsyg20261001")
        self.assertEqual(next_position.last_employee_sequence, 0)

        leave_employment(employment_id=original.pk, left_on=date(2026, 10, 9))
        replacement = rehire_employee(
            employee_id=original.employee_id,
            hired_on=date(2026, 10, 10),
            assignment=next_details,
        )
        self.assertEqual(replacement.employee_id, original.employee_id)
        self.assertEqual(replacement.employee_no, "jgcsyg20261010")
        self.assertEqual(replacement.episode_no, 2)


class ConcurrentEmployeeNumberingTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_first_departments_get_distinct_codes(self):
        ready = Barrier(2)

        def create(name):
            close_old_connections()
            try:
                ready.wait(timeout=10)
                return create_department(name=name).code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            codes = list(workers.map(create, ("直播部", "运营部")))
        self.assertCountEqual(codes, ["D0001", "D0002"])

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_first_positions_get_distinct_codes(self):
        department = Department.objects.create(code="live", name="直播组")
        ready = Barrier(2)

        def create(name):
            close_old_connections()
            try:
                ready.wait(timeout=10)
                return create_position(department_id=department.pk, name=name).code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            codes = list(workers.map(create, ("主播", "场控")))
        self.assertCountEqual(codes, ["P0001", "P0002"])

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_hires_on_one_position_get_distinct_numbers(self):
        department = Department.objects.create(code="live", name="直播组")
        position = create_position(department_id=department.pk, code="host", name="主播")
        details = AssignmentDetails(
            department_id=department.pk,
            position_id=position.pk,
            employment_type_code=Assignment.EmploymentType.REGULAR,
        )
        ready = Barrier(2)

        def hire(name):
            close_old_connections()
            try:
                ready.wait(timeout=10)
                return hire_employee(
                    full_name=name, hired_on=date(2026, 10, 1), assignment=details
                ).employee_no
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            numbers = list(workers.map(hire, ("张三", "赵四")))

        self.assertCountEqual(numbers, ["jgzs20261001", "jgzs20261001-02"])
        position.refresh_from_db()
        self.assertEqual(position.last_employee_sequence, 0)
        self.assertEqual(Employee.objects.count(), 2)
        self.assertEqual(Assignment.objects.filter(position=position).count(), 2)
