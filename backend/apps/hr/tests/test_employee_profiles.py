"""员工受限档案、试用事实和转正的回归用例。"""

from base64 import b64encode
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings

from apps.hr.models import Assignment, Employee, EmployeePrivate
from apps.hr.services.employee_profiles import read_employee_contacts, update_employee_profile
from apps.hr.services.employment import AssignmentDetails, get_roster, hire_employee, record_probation_plan, regularize_employment, transfer_assignment
from apps.pm.tests.employee_profiles_preview_urls import employee_profile


AES_KEYS = {"fixture": b64encode(b"a" * 32).decode(), "next": b64encode(b"b" * 32).decode()}
CONTACTS = {
    "mobile": "13900000001", "home_address": "合成样例地址",
    "emergency_contact_name": "合成联系姓名", "emergency_contact_phone": "13900000002",
}


@override_settings(
    MBOSS_PAYROLL_ACTIVE_KEY="fixture", MBOSS_PAYROLL_KEYS=AES_KEYS,
    MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"h" * 32).decode(),
)
class EmployeeProfileTests(TestCase):
    """敏感字段只存认证密文，普通档案读取不带受限资料。"""

    def test_sensitive_group_is_encrypted_and_scoped_read_omits_identity_number(self):
        employee = Employee.objects.create(full_name="旧样例")
        update_employee_profile(
            employee_id=employee.id, full_name="新样例", contacts=CONTACTS,
            identity_type_code="TEST_ID", identity_number="SAMPLE-00001",
        )
        record = EmployeePrivate.objects.get(employee=employee)
        self.assertNotIn(b"SAMPLE-00001", bytes(record.identity_ciphertext))
        self.assertNotIn(CONTACTS["mobile"].encode(), bytes(record.contact_ciphertext))
        self.assertEqual(read_employee_contacts(employee.id), CONTACTS)
        factory = RequestFactory()
        summary = employee_profile.__wrapped__(factory.get("/profile/"), employee.id)
        private = employee_profile.__wrapped__(factory.get("/profile/?contacts=1"), employee.id)
        self.assertNotIn(b"contacts", summary.content)
        self.assertIn(CONTACTS["mobile"].encode(), private.content)
        self.assertIn(b"TEST_ID", private.content)
        self.assertNotIn(b"SAMPLE-00001", private.content)
        self.assertNotIn(record.identity_lookup_digest.encode(), private.content)
        self.assertEqual(private.headers["Cache-Control"], "no-store")

    def test_duplicate_identity_across_rotation_rolls_back_other_changes(self):
        first = Employee.objects.create(full_name="第一个样例")
        second = Employee.objects.create(full_name="第二个样例")
        update_employee_profile(employee_id=first.id, identity_type_code="test_id", identity_number="sample-01")
        with override_settings(MBOSS_PAYROLL_ACTIVE_KEY="next"):
            with self.assertRaises(ValidationError):
                update_employee_profile(
                    employee_id=second.id, full_name="不应写入", contacts=CONTACTS,
                    identity_type_code="TEST_ID", identity_number="SAMPLE-01",
                )
        self.assertEqual(EmployeePrivate.objects.count(), 1)
        second.refresh_from_db()
        self.assertEqual(second.full_name, "第二个样例")

    def test_legacy_numbers_survive_partial_edits_and_can_be_corrected_or_cleared(self):
        from apps.hr.services.payroll_crypto import seal_payroll_payload
        employee = Employee.objects.create(full_name="历史样例")
        old = {**CONTACTS, "mobile":"1234567", "emergency_contact_phone":"010-12345678"}
        cipher, version = seal_payroll_payload(old, purpose="employee-contacts", identity=[employee.pk])
        EmployeePrivate.objects.create(employee=employee, contact_ciphertext=cipher, contact_key_version=version)
        update_employee_profile(employee_id=employee.pk, contacts={"home_address":"新地址"}, partial_contacts=True)
        self.assertEqual(read_employee_contacts(employee.pk), {**old, "home_address":"新地址"})
        for field in ("mobile", "emergency_contact_phone"):
            for invalid in (old[field], "12000000000", "１３９０００００００１", "139 0000 0001", "139000000010"):
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValidationError):
                    update_employee_profile(employee_id=employee.pk, contacts={field:invalid}, partial_contacts=True)
        update_employee_profile(employee_id=employee.pk, contacts={"mobile":CONTACTS["mobile"],
                                "emergency_contact_phone":None}, partial_contacts=True)
        self.assertEqual(read_employee_contacts(employee.pk), {**old, "home_address":"新地址", "mobile":CONTACTS["mobile"],
                                                             "emergency_contact_phone":None})

    def test_invalid_contacts_or_missing_keys_do_not_persist(self):
        employee = Employee.objects.create(full_name="样例员工")
        with self.assertRaises(ValidationError):
            update_employee_profile(employee_id=employee.id, contacts={**CONTACTS, "mobile": "bad"})
        with override_settings(MBOSS_HR_IDENTITY_LOOKUP_KEY=None):
            with self.assertRaises(ValidationError):
                update_employee_profile(employee_id=employee.id, identity_type_code="TEST", identity_number="SAMPLE")
        self.assertFalse(EmployeePrivate.objects.exists())
        update_employee_profile(employee_id=employee.id, contacts=CONTACTS)
        with override_settings(MBOSS_PAYROLL_KEYS={}):
            with self.assertRaises(ValidationError):
                read_employee_contacts(employee.id)


class RegularizationTests(TestCase):
    """转正确认形成新任职期间并保留原任用和工号。"""

    hire_day = date(2026, 10, 1)
    confirmed_day = date(2026, 11, 10)

    def _hire(self, employment_type="PROBATION"):
        supervisor = Employee.objects.create(full_name="样例直属上级")
        return hire_employee(
            full_name="试用样例", hired_on=self.hire_day, employee_no="LEGACY.1",
            assignment=AssignmentDetails(
                department_id=None, position_name="历史岗位名称", job_title="历史职务", grade_code="G3",
                position_grade_level=3, manager_employee_id=supervisor.id, employment_type_code=employment_type,
            ),
        )

    def test_regularization_and_roster_preserve_both_sides_of_effective_date(self):
        job = self._hire()
        recorded = record_probation_plan(
            employment_id=job.id, probation_months=2, probation_ends_on=date(2026, 12, 1),
        )
        self.assertEqual(recorded.probation_months, 2)
        kwargs = {"employment_id": job.id, "effective_on": self.confirmed_day, "change_reason": "复核试用后转正"}
        new = regularize_employment(**kwargs)
        self.assertEqual(regularize_employment(**kwargs).pk, new.pk)
        job.refresh_from_db()
        previous = get_roster(as_of=self.confirmed_day - timedelta(days=1)).get(pk=job.id)
        today = get_roster(as_of=self.confirmed_day).get(pk=job.id)
        self.assertEqual(job.regularized_on, self.confirmed_day)
        self.assertEqual(previous.employee_no, today.employee_no)
        self.assertEqual(today.employee_no, "LEGACY.1")
        old_assignment, new_assignment = previous.effective_assignments[0], today.effective_assignments[0]
        self.assertEqual(old_assignment.valid_to, self.confirmed_day)
        self.assertEqual(old_assignment.employment_type_code, Assignment.EmploymentType.PROBATION)
        self.assertEqual(new_assignment.change_type_code, Assignment.ChangeType.REGULARIZE)
        self.assertEqual(new_assignment.employment_type_code, Assignment.EmploymentType.REGULAR)
        self.assertEqual(new_assignment.position_name, old_assignment.position_name)
        self.assertEqual(new_assignment.manager_employee_id, old_assignment.manager_employee_id)
        self.assertEqual(new_assignment.position_grade_level, old_assignment.position_grade_level)
        self.assertEqual(job.probation_ends_on, date(2026, 12, 1))

    def test_wrong_transition_does_not_change_history(self):
        job = self._hire()
        with self.assertRaises(ValidationError):
            transfer_assignment(
                employment_id=job.id, effective_on=self.confirmed_day,
                assignment=AssignmentDetails(department_id=None, employment_type_code="REGULAR"),
            )
        with self.assertRaises(ValidationError):
            regularize_employment(employment_id=job.id, effective_on=job.hired_on)
        self.assertEqual(job.assignments.count(), 1)
        job.refresh_from_db()
        self.assertIsNone(job.regularized_on)
