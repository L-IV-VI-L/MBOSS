"""核对人员成本来源版本、应发边界及多任用单位社保守恒。"""

from base64 import b64encode
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from apps.hr.employee_cost_models import EmployeeMonthCostLine
from apps.hr.models import Assignment, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employee_costs import (
    EmployerSocialAllocation, confirm_employee_month_cost, get_employee_month_cost_amount,
    get_employee_month_cost_handoff, get_employee_month_cost_line_details, prepare_employee_month_cost,
)
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll import confirm_payroll_gross, create_payroll_batch, prepare_payroll
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department


MONTH = date(2026, 11, 1)
END = date(2026, 12, 1)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"q" * 32).decode()})
class EmployeeCostTests(TestCase):
    def setUp(self):
        department = Department.objects.create(code="ops", name="运营")
        self.assignment = AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR)
        self.job = hire_employee(full_name="人员成本样例", employee_no="COST-01", hired_on=MONTH, assignment=self.assignment)
        self.batch = create_payroll_batch(batch_code="COST202611", period_month=MONTH,
                                          business_period_start=MONTH, business_period_end=END)

    def payroll(self, employment, *, amount="1000.00", wage_valid_to=None, confirm=True):
        wage = record_wage_standard(
            employee_id=employment.employee_id, employment_id=employment.pk, valid_from=employment.hired_on, valid_to=wage_valid_to,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": amount, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"wage-{employment.pk}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = record_attendance_month(
            employee_id=employment.employee_id, employment_id=employment.pk, period_month=MONTH,
            source=AttendanceSource("MANUAL", f"attendance-{employment.pk}", "1"), unit_code="DAY", required_units="20", credited_units="20",
        )
        row = prepare_payroll(batch_id=self.batch.pk, employment_id=employment.pk, attendance_id=confirm_attendance_month(attendance.pk).pk)
        return confirm_payroll_gross(row.pk) if confirm else row

    def social(self, *, employer="200.00", previous=None):
        source = record_social_input(
            employee_id=self.job.employee_id, period_month=MONTH, source_system_code="FINANCE", source_record_key="cost-social",
            source_version_key="2" if previous else "1", source_reference="本月社保账单", personal_amount="100.00", employer_amount=employer,
            supersedes_id=previous.pk if previous else None, change_reason="单位社保账单更正" if previous else None,
        )
        return confirm_social_input(source.pk)

    def cost(self, payroll_ids, social_id=None, **options):
        return prepare_employee_month_cost(employee_id=self.job.employee_id, period_month=MONTH,
                                            payroll_record_ids=payroll_ids, social_input_id=social_id, **options)

    def test_gross_plus_employer_social_without_net_tax_or_payment(self):
        wage = self.payroll(self.job)
        social = self.social()
        self.assertIsNone(wage.adopted_tax_id)
        self.assertEqual(wage.status_code, RecordStatus.DRAFT)
        cost = self.cost([wage.pk], social.pk)
        self.assertEqual(self.cost([wage.pk], social.pk).pk, cost.pk)
        self.assertNotIn(b'"cost_amount"', bytes(cost.amount_ciphertext))
        self.assertEqual(get_employee_month_cost_amount(cost), Decimal("1200.00"))
        lines = {line.cost_component_code: line for line in cost.lines.all()}
        self.assertEqual(lines[EmployeeMonthCostLine.Component.GROSS_WAGE].payroll_record_id, wage.pk)
        self.assertEqual(lines[EmployeeMonthCostLine.Component.EMPLOYER_SOCIAL].social_input_id, social.pk)
        self.assertEqual(get_employee_month_cost_line_details(lines[EmployeeMonthCostLine.Component.EMPLOYER_SOCIAL])["amount"], "200.00")
        with self.assertRaises(ValidationError):
            get_employee_month_cost_handoff(cost.pk)
        confirmed = confirm_employee_month_cost(cost.pk)
        handoff = get_employee_month_cost_handoff(confirmed.pk)
        self.assertEqual(handoff.cost_amount, Decimal("1200.00"))
        self.assertEqual(handoff.employee_id, self.job.employee_id)
        self.assertEqual(confirm_employee_month_cost(cost.pk).confirmed_at, confirmed.confirmed_at)

    def test_rehire_requires_explicit_bounded_employer_social_allocations(self):
        split = date(2026, 11, 10)
        leave_employment(employment_id=self.job.pk, left_on=date(2026, 11, 9))
        second = rehire_employee(employee_id=self.job.employee_id, employee_no="COST-02", hired_on=split, assignment=self.assignment)
        first_wage = self.payroll(self.job, wage_valid_to=split)
        second_wage = self.payroll(second, amount="500.00")
        payroll_ids = [second_wage.pk, first_wage.pk]
        social = self.social()
        pending = self.cost(payroll_ids, social.pk)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(get_employee_month_cost_amount(pending))
        with self.assertRaisesMessage(ValidationError, "不能超过已确认账单金额"):
            self.cost(payroll_ids, social.pk, supersedes_id=pending.pk, correction_reason="核对拆分", employer_allocations=[
                EmployerSocialAllocation(self.job.pk, "150", "原任用已核对"), EmployerSocialAllocation(second.pk, "51", "再入职已核对"),
            ])
        draft = self.cost(payroll_ids, social.pk, supersedes_id=pending.pk, correction_reason="核对拆分", employer_allocations=[
            EmployerSocialAllocation(self.job.pk, "150", "原任用已核对"), EmployerSocialAllocation(second.pk, "50", "再入职已核对"),
        ])
        result = confirm_employee_month_cost(draft.pk)
        self.assertEqual(get_employee_month_cost_handoff(result.pk).cost_amount, Decimal("1700.00"))
        self.assertEqual(result.lines.filter(cost_component_code="EMPLOYER_SOCIAL").count(), 2)
        self.assertEqual(result.lines.filter(cost_component_code="EMPLOYER_SOCIAL", social_input_id=social.pk).count(), 2)

    def test_missing_gross_and_revised_social_require_a_new_cost_version(self):
        draft_wage = self.payroll(self.job, confirm=False)
        social = self.social(employer="0")
        pending = self.cost([draft_wage.pk], social.pk)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        confirm_payroll_gross(draft_wage.pk)
        draft = self.cost([draft_wage.pk], social.pk, supersedes_id=pending.pk, correction_reason="应发已确认")
        original = confirm_employee_month_cost(draft.pk)
        new_social = self.social(employer="20", previous=social)
        with self.assertRaisesMessage(ValidationError, "最新已确认的社保账单"):
            self.cost([draft_wage.pk], social.pk, supersedes_id=original.pk, correction_reason="重新核对")
        new_cost = self.cost([draft_wage.pk], new_social.pk, supersedes_id=original.pk, correction_reason="单位社保更正")
        new_cost = confirm_employee_month_cost(new_cost.pk)
        self.assertEqual(get_employee_month_cost_handoff(original.pk).cost_amount, Decimal("1000.00"))
        self.assertEqual(get_employee_month_cost_handoff(new_cost.pk).cost_amount, Decimal("1020.00"))
