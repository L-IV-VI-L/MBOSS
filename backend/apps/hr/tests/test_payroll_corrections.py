"""验证已入账项目绩效更正的金额、版本链和重复提交。"""

from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Assignment, MemberPlan, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, payroll_amounts, payroll_adjustment_amount, prepare_payroll, record_tax_feedback,
)
from apps.hr.services.payroll_corrections import list_performance_correction_lines, record_performance_correction, review_performance_correction
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.performance import confirm_member_plan, create_plan, create_plan_version
from apps.hr.services.performance_inputs import record_performance_input
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.org.models import Department
from apps.pm.models import Client, MonthlyMetric, Project, ProjectVersion
from apps.pm.services.operations import record_project_member


class PayrollCorrectionTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        dept = Department.objects.create(code="OPS", name="运营")
        self.job = hire_employee(full_name="历史工资样例", employee_no="DELTA001", hired_on=self.month,
            assignment=AssignmentDetails(dept.pk, "经理", Assignment.EmploymentType.REGULAR))
        client = Client.objects.create(client_code="C2026110001", code_month=self.month, sequence_no=1,
            name="补差样例客户", create_request_key="delta-client", create_request_fingerprint="a" * 64)
        self.project = Project.objects.create(client=client, department=dept, starts_on=self.month,
            project_code="P2026110001", code_month=self.month, sequence_no=1, name="补差样例品牌",
            create_request_key="delta-project", create_request_fingerprint="b" * 64)
        self.version = ProjectVersion.objects.create(project=self.project, revision_no=1,
            effective_from_at=datetime(2026, 11, 1, tzinfo=timezone.get_default_timezone()), department=dept,
            department_name_snapshot=dept.name, project_name_snapshot=self.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now())
        self.member = record_project_member(project_id=self.project.pk, employee_id=self.job.employee_id,
                                           role_code="MANAGER", valid_from=self.month)
        plan = create_plan(plan_code="delta_gsv", name="样例品牌 GSV")
        version = create_plan_version(plan_id=plan.pk, valid_from=self.month, input_schema=[
            {"code": "project_gsv", "value_type": "DECIMAL", "unit_code": "CNY"},
        ], parameter_values=[{"code": "rate", "value_type": "DECIMAL", "unit_code": "RATIO", "value": "0.005"}],
            expression={"kind": "call", "operator": "MUL", "arguments": [
                {"kind": "input", "code": "project_gsv"}, {"kind": "parameter", "code": "rate"},
            ]})
        self.binding = confirm_member_plan(version_id=version.pk, scope_code=MemberPlan.Scope.PROJECT, scope_id=self.project.pk,
            role_code="MANAGER", valid_from=self.month, samples=[{"inputs": {"project_gsv": "200"}, "expected": "1.00"}])
        self.metric = self.input = self.item = None
        original_item = self._performance("200")
        wage = record_wage_standard(employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "6000.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="delta-wage", source_version_key="1")
        confirm_wage_standard(wage.pk)
        social = record_social_input(employee_id=self.job.employee_id, period_month=self.month,
            source_system_code="FINANCE", source_record_key="delta-social", source_version_key="1", personal_amount="0")
        self.social = confirm_social_input(social.pk)
        self.attendance = record_attendance_month(employee_id=self.job.employee_id, employment_id=self.job.pk,
            period_month=self.month, source=AttendanceSource("MANUAL", "delta-attendance", "1"), unit_code="DAY",
            required_units=Decimal("24"), credited_units=Decimal("24"), confirm=True)
        batch = self._batch("DELTA-ORIGIN")
        prepared = prepare_payroll(batch_id=batch.pk, employment_id=self.job.pk, attendance_id=self.attendance.pk,
                                    performance_ids=[original_item.pk])
        self.original = self._settle(confirm_payroll_gross(prepared.pk))
        self.line = self.original.lines.get(line_code="PERFORMANCE")

    def _batch(self, code, *, kind="REGULAR", **values):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
            business_period_end=self.end, batch_kind_code=kind, **values)

    def _new_metric(self, value):
        no = self.metric.revision_no + 1 if self.metric else 1
        self.metric = MonthlyMetric.objects.create(project=self.project, project_version=self.version, period_month=self.month,
            final_gsv=value, revision_no=no, supersedes=self.metric, source_system_code="PM", source_record_key="delta-metric",
            source_version_key=str(no), source_line_key="ROOT", live_duration_seconds=3600,
            input_manifest_digest="c" * 64, input_manifest={}, status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now())

    def _performance(self, value=None):
        if value is not None:
            self._new_metric(value)
        no = self.metric.revision_no
        self.input = record_performance_input(input_key="delta-input", employee_id=self.job.employee_id, period_month=self.month,
            employment_id=self.job.pk, member_id=self.member.pk, member_plan_id=self.binding.pk,
            plan_version_id=self.binding.plan_version_id, business_period_start=self.month, business_period_end=self.end,
            monthly_metric_id=self.metric.pk, source_system_code="MANUAL", source_record_key="delta-input", source_version_key=str(no),
            confirm=True, supersedes_id=self.input.pk if self.input else None,
            correction_reason="业绩已更正" if self.input else None)
        self.item = confirm_performance_result(calculate_performance_result(performance_input_id=self.input.pk,
            supersedes_id=self.item.pk if self.item else None, correction_reason="业绩已更正" if self.item else None).pk)
        return self.item

    def _settle(self, gross):
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="0",
                                  source=FeedbackSource("FINANCE", f"delta-tax-{gross.pk}", "1"))
        net = confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=self.social.pk,
                                  personal_social_amount="0", social_allocation_note="账单已核对")
        close_payroll_batch(gross.batch_id)
        return net

    def _record(self, **values):
        defaults = dict(original_line_id=self.line.pk, revised_item_id=self.item.pk, period_month=self.month, reason="核对项目更正")
        return record_performance_correction(**(defaults | values))

    def test_frozen_difference_then_adds_only_the_unsettled_increment(self):
        v2 = self._performance("500")
        self.assertEqual(list(list_performance_correction_lines(self.month)), [self.line])
        review = review_performance_correction(self.line.pk)
        self.assertEqual((review.original_amount, review.revised_amount, review.delta),
                         (Decimal("1.00"), Decimal("2.50"), Decimal("1.50")))
        item = self._record()
        self.assertEqual(self._record().pk, item.pk)
        self.assertEqual(item.status_code, RecordStatus.DRAFT)
        self.assertEqual(item.original_performance_line_id, self.line.pk)
        self.assertEqual(item.revised_performance_item_id, v2.pk)
        self.assertNotIn(b"2.50", bytes(item.amount_ciphertext))
        with self.assertRaises(ValidationError):
            self._record(reason="与已登记内容不同")
        with self.assertRaises(ValidationError):
            self._batch("DELTA-ORIGIN", supersedes_id=self.original.batch_id, change_reason="重算原批次")

        confirm_payroll_adjustment(item.pk)
        supplement = self._batch("DELTA-SUPPLEMENT", kind="SUPPLEMENT")
        row = prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[item.pk])
        gross = confirm_payroll_gross(row.pk)
        v3 = self._performance("600")
        self.assertTrue(review_performance_correction(self.line.pk).waiting_for_payroll)
        with self.assertRaisesMessage(ValidationError, "完成该批次实发及封账"):
            self._record()
        self._settle(gross)
        self.assertEqual(review_performance_correction(self.line.pk).baseline_item_id, v2.pk)
        increment = self._record()
        self.assertEqual(increment.revised_performance_item_id, v3.pk)
        self.assertEqual(payroll_adjustment_amount(increment), "0.50")
        self.original.refresh_from_db()
        self.assertEqual(payroll_amounts(self.original)["gross_amount"], "6001.00")
        self.assertEqual(payroll_amounts(self.original)["net_amount"], "6001.00")

    def test_empty_successor_keeps_frozen_supplement_adopted(self):
        self._performance("500")
        adjustment = confirm_payroll_adjustment(self._record().pk)
        supplement = self._batch("DELTA-SUPPLEMENT", kind="SUPPLEMENT")
        row = prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])
        gross = confirm_payroll_gross(row.pk)
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="0",
                                  source=FeedbackSource("FINANCE", "unclosed-supplement-tax", "1"))
        confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=self.social.pk,
                            personal_social_amount="0", social_allocation_note="本次无社保扣款")
        self._batch(supplement.batch_code, kind="SUPPLEMENT", supersedes_id=supplement.pk, change_reason="后继草稿")
        self._performance("600")
        review = review_performance_correction(self.line.pk)
        self.assertTrue(review.waiting_for_payroll)
        self.assertIsNone(review.pending)
        with self.assertRaisesMessage(ValidationError, "完成该批次实发及封账"):
            self._record()
        other = self._batch("DELTA-REPEATED", kind="SUPPLEMENT")
        with self.assertRaisesMessage(ValidationError, "调整事项已计入有效工资批次"):
            prepare_payroll(batch_id=other.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])

    def test_latest_can_replace_unadopted_delta_and_zero_never_creates_one(self):
        self._performance("500")
        pending = self._record()
        self._performance("300")
        with self.assertRaises(ValidationError):
            confirm_payroll_adjustment(pending.pk)
        with self.assertRaisesMessage(ValidationError, "明确选择由本版替代"):
            self._record()
        current = self._record(replace_pending_id=pending.pk)
        self.assertEqual(current.supersedes_id, pending.pk)
        self.assertEqual(payroll_adjustment_amount(current), "0.50")
        self._performance("200")
        self.assertEqual(review_performance_correction(self.line.pk).delta, Decimal("0.00"))
        with self.assertRaisesMessage(ValidationError, "无应补差额"):
            self._record(replace_pending_id=current.pk)
        self.assertEqual(PayrollAdjustment.objects.count(), 2)

    def test_new_brand_month_version_invalidates_unadopted_delta_and_gross_confirmation(self):
        self._performance("500")
        pending = confirm_payroll_adjustment(self._record().pk)
        supplement = self._batch("DELTA-STALE-SOURCE", kind="SUPPLEMENT")
        row = prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[pending.pk])
        self._new_metric("700")

        self.assertEqual(list(list_performance_correction_lines(self.month)), [])
        with self.assertRaisesMessage(ValidationError, "采用的项目来源已有确认更正"):
            review_performance_correction(self.line.pk)
        with self.assertRaisesMessage(ValidationError, "采用的项目来源已有确认更正"):
            confirm_payroll_gross(row.pk)
        row.refresh_from_db()
        self.assertIsNone(row.gross_confirmed_at)
        self.assertEqual(payroll_amounts(self.original)["gross_amount"], "6001.00")

        self._performance()
        replacement = self._record(replace_pending_id=pending.pk)
        self.assertEqual(payroll_adjustment_amount(replacement), "2.50")
