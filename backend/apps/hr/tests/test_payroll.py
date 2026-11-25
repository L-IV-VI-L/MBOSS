"""核对薪资冻结、交接重送、缺税及确认零税额。"""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import re
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.hr.models import Assignment, PayrollAdjustment, PayrollLine, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
from apps.hr.services.payroll import (
    FeedbackSource, WageSegmentAllocation, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, get_payroll_wage_segments, open_pending_payroll, payroll_amounts, payroll_finance_handoff,
    payroll_line_details, prepare_payroll,
    record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_adjustment_sources import linked_adjustment_needs_review, list_payroll_adjustment_sources
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.positions import create_position
from apps.hr.services.special_events import confirm_special_event, record_special_event
from apps.org.models import Department


class PayrollTests(TestCase):
    """使用合成标准和已确认出勤，验证工资及财务版本边界。"""

    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        department = Department.objects.create(code="PAY", name="计薪样例部门")
        position = create_position(department_id=department.pk, code="LEAD", name="运营")
        self.job = hire_employee(full_name="工资样例", hired_on=self.month, assignment=AssignmentDetails(
            department_id=department.pk, position_id=position.pk, employment_type_code=Assignment.EmploymentType.REGULAR,
        ))
        wage = record_wage_standard(employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "6000.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="wage", source_version_key="1")
        self.wage = confirm_wage_standard(wage.pk)
        self.social = record_social_input(employee_id=self.job.employee_id, period_month=self.month,
            source_system_code="FINANCE", source_record_key="social", source_version_key="1", personal_amount="500.00", employer_amount="650.00")
        self.social = confirm_social_input(self.social.pk)
        attendance = record_attendance_month(employee_id=self.job.employee_id, employment_id=self.job.pk,
            period_month=self.month, source=AttendanceSource("MANUAL", "attendance", "1"), unit_code="DAY",
            required_units=Decimal("24"), credited_units=Decimal("20"))
        self.attendance = confirm_attendance_month(attendance.pk)
        self.batch = self._batch("PAY-202611")

    def _batch(self, code, **values):
        return create_payroll_batch(batch_code=code, period_month=self.month,
            business_period_start=self.month, business_period_end=self.end, **values)

    def _prepare(self, batch=None, **values):
        return prepare_payroll(batch_id=(batch or self.batch).pk, employment_id=self.job.pk, attendance_id=self.attendance.pk, **values)

    def _raise_midmonth(self):
        wage = record_wage_standard(employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=date(2026, 11, 16),
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "9000.00", "attendance_policy_code": "PRORATE"},
                   {"item_code": "FIXED", "item_name_snapshot": "固定补贴", "amount": "300.00", "attendance_policy_code": "NOT_PRORATE"}],
            source_system_code="MANUAL", source_record_key="wage", source_version_key="2",
            supersedes_id=self.wage.pk, change_reason="工资自月中调整")
        return confirm_wage_standard(wage.pk)

    def test_overlapping_regular_and_adhoc_drafts_cannot_both_freeze_after_attendance_revision(self):
        second = self._batch("DUPLICATE-ADHOC", batch_kind_code="ADHOC")
        second_draft = self._prepare(second)
        confirm_payroll_gross(self._prepare().pk)
        with self.assertRaisesMessage(ValidationError, "计薪期间已进入其他工资批次"):
            confirm_payroll_gross(second_draft.pk)
        revision = confirm_attendance_month(record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", "attendance", "2"), supersedes_id=self.attendance.pk,
            adjustment_reason="修正本月出勤", unit_code="DAY", required_units="24", credited_units="21",
        ).pk)
        with self.assertRaisesMessage(ValidationError, "计薪期间已进入其他工资批次"):
            prepare_payroll(batch_id=self._batch("REVISED-OTHER").pk, employment_id=self.job.pk, attendance_id=revision.pk)
        replacement = self._batch(self.batch.batch_code, supersedes_id=self.batch.pk, change_reason="更正原批次")
        replacement_draft = prepare_payroll(batch_id=replacement.pk, employment_id=self.job.pk, attendance_id=revision.pk)
        self.assertIsNotNone(confirm_payroll_gross(replacement_draft.pk).gross_confirmed_at)

    def test_adjacent_full_payroll_periods_do_not_conflict(self):
        pivot = date(2026, 11, 16)
        first = create_payroll_batch(batch_code="FIRST-PERIOD", period_month=self.month,
                                     business_period_start=self.month, business_period_end=pivot)
        second = create_payroll_batch(batch_code="SECOND-PERIOD", period_month=self.month,
                                      business_period_start=pivot, business_period_end=self.end, batch_kind_code="ADHOC")
        self.assertIsNotNone(confirm_payroll_gross(self._prepare(first).pk).gross_confirmed_at)
        self.assertIsNotNone(confirm_payroll_gross(self._prepare(second).pk).gross_confirmed_at)

    def test_midmonth_uses_confirmed_allocation_and_reconciles_attendance(self):
        newer = self._raise_midmonth()
        pivot = newer.valid_from
        context = get_payroll_wage_segments(batch_id=self.batch.pk, employment_id=self.job.pk, attendance_id=self.attendance.pk)
        self.assertEqual([item["wage_standard_id"] for item in context["segments"]], [self.wage.pk, newer.pk])
        self.assertIsNone(context["segments"][0]["standard_fixed_amount"])
        self.assertEqual(context["segments"][1]["standard_fixed_amount"], "300.00")
        first = WageSegmentAllocation(self.wage.pk, self.month, pivot, "12", "10", "3000.01", None, "前段核定单")
        second = WageSegmentAllocation(newer.pk, pivot, self.end, "12", "10", "4500.00", "150.00", "后段核定单")
        for invalid in ([], [first, replace(second, credited_units="9")], [first, replace(second, fixed_amount=None)],
                        [replace(first, prorated_base="3000.001"), second], [first, replace(second, wage_standard_id=self.wage.pk)]):
            with self.subTest(allocations=invalid), self.assertRaises(ValidationError):
                self._prepare(segment_allocations=invalid)
        self.assertFalse(self.batch.records.exists())
        trial = self._prepare(segment_allocations=[first, second])
        self.assertEqual(payroll_amounts(trial)["gross_amount"], "6400.01")
        self.assertEqual(self._prepare(segment_allocations=[replace(first, required_units="12.000"), second]).pk, trial.pk)
        confirmed = confirm_payroll_gross(trial.pk)
        self.assertEqual(payroll_finance_handoff(confirmed)["gross_amount"], "6400.01")
        lines = list(confirmed.lines.all())
        self.assertEqual([line.wage_standard_id for line in lines], [self.wage.pk, newer.pk])
        self.assertEqual([payroll_line_details(line)["amount"] for line in lines], ["2500.01", "3900.00"])
        self.assertEqual(payroll_line_details(lines[1])["allocation_reference"], "后段核定单")
        self.assertNotIn(b"4500.00", bytes(lines[1].amount_ciphertext))
        # 工资详情的分段核定额取当时工资行，不能用月标准 9000 元替代后段的 4500 元。
        tax = record_tax_feedback(payroll_id=confirmed.pk, gross_fingerprint=confirmed.gross_fingerprint,
                                  tax_amount="0", source=FeedbackSource("FINANCE","wage-segments","1"))
        confirm_payroll_net(confirmed.pk, social_input_id=self.social.pk, tax_input_id=tax.pk)
        from apps.core.models import User
        from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
        from apps.rbac.services.catalog import synchronize_catalog
        from apps.rbac.services.registry import get_catalog
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            admin = User.objects.create_superuser("wage_segments_reader", PASSWORD, must_change_password=False)
            synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
            sign_in(self.client,admin.username)
        data = self.client.get(f"/api/hr/payroll/{confirmed.pk}/").json()
        first, second = data["adopted_wages"]
        self.assertEqual((first["amount"],first["end"],second["start"]), ("2500.01",pivot.isoformat(),pivot.isoformat()))
        self.assertEqual((second["prorated_base"],second["fixed_amount"],second["amount"]), ("4500.00","150.00","3900.00"))
        self.assertEqual({item["amount"] for item in second["items"]}, {"9000.00","300.00"})

    def test_confirmation_rejects_stale_wage_segments_without_touching_trial(self):
        trial = self._prepare()
        self._raise_midmonth()
        with self.assertRaisesMessage(ValidationError, "工资标准已有变化"):
            confirm_payroll_gross(trial.pk)
        test_database = settings.DATABASES["default"]["NAME"]
        with override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True), patch(
            "apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(test_database)),
        ):
            response = self.client.post(f"/api/preview/payroll/{trial.pk}/gross/", {}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"wage_validation": "wage_segments_changed"})
        trial.refresh_from_db()
        self.assertIsNone(trial.gross_confirmed_at)
        self.assertEqual(payroll_amounts(trial)["gross_amount"], "5000.00")

    def test_linked_special_adjustment_tracks_source_correction_and_excludes_paid_history(self):
        facts = {"event_type_code": "MANUAL", "period_month": self.month, "occurred_on": self.month,
                 "beneficiary_employment_id": self.job.pk, "source_system_code": "MANUAL",
                 "source_record_key": "confirmed-special", "event_description": "专项发放依据"}
        version_one = confirm_special_event(record_special_event(**facts, manual_amount="18", source_version_key="1").pk)
        choices = {"employment_id": self.job.pk, "period_month": self.month, "limit": 20}
        params = {"employment_id": self.job.pk, "period_month": self.month, "category_code": "REWARD", "source": None,
                  "reason": "核定本次实际发放"}
        self.assertEqual([item["id"] for item in list_payroll_adjustment_sources(**choices)["special"]], [version_one.pk])
        draft = record_payroll_adjustment(**params, amount="16", special_event_id=version_one.pk)
        self.assertEqual(draft.pk, record_payroll_adjustment(**params, amount="16.00", special_event_id=version_one.pk).pk)
        new_version = record_special_event(**facts, manual_amount="28", source_version_key="2",
                                           supersedes_id=version_one.pk, correction_reason="上游来源核对更正")
        self.assertEqual(list_payroll_adjustment_sources(**choices)["special"][0]["id"], version_one.pk)
        confirm_special_event(new_version.pk)
        with self.assertRaisesMessage(ValidationError, "来源已有已确认更正"):
            confirm_payroll_adjustment(draft.pk)
        self.assertTrue(PayrollAdjustment.objects.annotate(needs_review=linked_adjustment_needs_review()).get(pk=draft.pk).needs_review)
        source, = list_payroll_adjustment_sources(**choices)["special"]
        self.assertEqual((source["id"], source["previous_id"]), (new_version.pk, draft.pk))
        adjustment = record_payroll_adjustment(**params, amount="27", special_event_id=new_version.pk, supersedes_id=draft.pk)
        confirm_payroll_adjustment(adjustment.pk)
        payroll = confirm_payroll_gross(self._prepare(adjustment_ids=[adjustment.pk]).pk)
        line = payroll.lines.get(adjustment=adjustment)
        self.assertEqual(line.source_snapshot["special_event_revision"], 2)
        self.assertEqual(payroll_line_details(line)["amount"], "27.00")
        self.assertEqual(list_payroll_adjustment_sources(**choices)["special"], [])

    def test_confirm_tax_and_payment_without_mutating_gross_version(self):
        pending = open_pending_payroll(batch_id=self.batch.pk, employee_id=self.job.employee_id)
        self.assertIsNone(pending.employment_id)
        with self.assertRaises(ValidationError):
            confirm_payroll_gross(pending.pk)
        reward = record_payroll_adjustment(employment_id=self.job.pk, period_month=self.month, category_code="REWARD",
            amount="200", reason="核对的奖励", source=FeedbackSource("MANUAL", "payroll-reward", "1"))
        penalty = record_payroll_adjustment(employment_id=self.job.pk, period_month=self.month, category_code="PENALTY",
            amount="-100", reason="核对的扣罚", source=FeedbackSource("MANUAL", "payroll-penalty", "1"))
        confirm_payroll_adjustment(reward.pk)
        confirm_payroll_adjustment(penalty.pk)
        row = self._prepare(adjustment_ids=[reward.pk, penalty.pk])
        self.assertEqual(row.pk, pending.pk)
        self.assertEqual(payroll_amounts(row)["gross_amount"], "5100.00")
        self.assertNotIn(b"5100.00", bytes(row.amount_ciphertext))
        row = confirm_payroll_gross(row.pk)
        original = bytes(row.amount_ciphertext)
        packet = payroll_finance_handoff(row)
        self.assertEqual(packet["employment_id"], self.job.pk)
        self.assertEqual(packet["gross_amount"], "5100.00")
        self.assertEqual(PayrollLine.objects.filter(payroll_record=row).count(), 3)
        with self.assertRaises(ValidationError):
            confirm_payroll_net(row.pk, social_input_id=self.social.pk, tax_input_id=999)
        source = FeedbackSource("FINANCE", "tax-statement", "1")
        with self.assertRaises(ValidationError):
            record_tax_feedback(payroll_id=row.pk, gross_fingerprint="wrong", tax_amount="0", source=source)
        tax = record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount="0", source=source)
        self.assertEqual(tax.pk, record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint,
            tax_amount="0.00", source=source).pk)
        with self.assertRaises(ValidationError):
            record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount="5", source=source)
        final = confirm_payroll_net(row.pk, social_input_id=self.social.pk, tax_input_id=tax.pk)
        self.assertEqual(payroll_amounts(final)["net_amount"], "4600.00")
        self.assertEqual(bytes(final.amount_ciphertext), original)
        self.assertEqual(final.gross_fingerprint, packet["gross_fingerprint"])
        self.assertEqual(close_payroll_batch(self.batch.pk).status_code, RecordStatus.CONFIRMED)
        self.assertFalse(final.paymentfeedback_entries.exists())
        feedback = record_payment_feedback(payroll_id=row.pk, payment_status_code="PAID", occurred_at=timezone.now(),
            payment_amount="4600.00", source=FeedbackSource("FINANCE", "bank-confirm", "1"))
        self.assertEqual(feedback.payment_status_code, "PAID")
        with self.assertRaises(ValidationError):
            self._batch(self.batch.batch_code, supersedes_id=self.batch.pk, change_reason="重算已付批次")

    def test_old_tax_feedback_stays_on_original_gross(self):
        before = confirm_payroll_gross(self._prepare().pk)
        revision = self._batch(self.batch.batch_code, supersedes_id=self.batch.pk, change_reason="核对应发来源")
        after = confirm_payroll_gross(self._prepare(revision).pk)
        self.assertNotEqual(before.gross_fingerprint, after.gross_fingerprint)
        old_tax = record_tax_feedback(payroll_id=before.pk, gross_fingerprint=before.gross_fingerprint, tax_amount="50.00",
            source=FeedbackSource("FINANCE", "late-tax", "1"))
        with self.assertRaises(ValidationError):
            confirm_payroll_net(after.pk, social_input_id=self.social.pk, tax_input_id=old_tax.pk)
        self.assertNotIn("net_amount", payroll_amounts(after))

    def test_independent_supplement_for_departed_employee_keeps_original_payroll(self):
        original = confirm_payroll_gross(self._prepare().pk)
        tax = record_tax_feedback(payroll_id=original.pk, gross_fingerprint=original.gross_fingerprint,
                                  tax_amount="0", source=FeedbackSource("FINANCE", "original-tax", "1"))
        original = confirm_payroll_net(original.pk, social_input_id=self.social.pk, tax_input_id=tax.pk)
        close_payroll_batch(self.batch.pk)
        leave_employment(employment_id=self.job.pk, left_on=date(2026, 11, 30))
        original_payload = payroll_amounts(original)
        supplement_month = self.end
        facts = dict(employment_id=self.job.pk, period_month=supplement_month, category_code="CORRECTION",
                     reason="核对历史应发差额", source=FeedbackSource("MANUAL", "reviewed-supplement", "1"),
                     original_payroll_id=original.pk)
        with self.assertRaises(ValidationError):
            record_payroll_adjustment(amount="73.255", **facts)
        item = record_payroll_adjustment(amount="73.25", **facts)
        self.assertEqual(item.pk, record_payroll_adjustment(amount="73.25", **facts).pk)
        with self.assertRaises(ValidationError):
            record_payroll_adjustment(amount="73.26", **facts)

        def new_batch(code):
            return create_payroll_batch(batch_code=code, period_month=supplement_month,
                business_period_start=supplement_month, business_period_end=date(2027, 1, 1), batch_kind_code="SUPPLEMENT")

        correction = new_batch("PAY-SUPPLEMENT")
        prepare = dict(batch_id=correction.pk, employment_id=self.job.pk, adjustment_ids=[item.pk])
        with self.assertRaises(ValidationError):
            prepare_payroll(**prepare)
        confirm_payroll_adjustment(item.pk)
        with self.assertRaises(ValidationError):
            prepare_payroll(**prepare, attendance_id=self.attendance.pk)
        row = prepare_payroll(**prepare)
        self.assertIsNone(row.attendance_month_id)
        self.assertEqual(row.assignment_id, original.assignment_id)
        self.assertEqual(row.lines.get().source_snapshot["original_gross_fingerprint"], original.gross_fingerprint)
        row = confirm_payroll_gross(row.pk)
        self.assertEqual(payroll_finance_handoff(row)["batch_kind_code"], "SUPPLEMENT")
        self.assertEqual(payroll_finance_handoff(row)["gross_amount"], "73.25")
        with self.assertRaises(ValidationError):
            prepare_payroll(**{**prepare, "batch_id": new_batch("PAY-DUPLICATE").pk})

        social = record_social_input(employee_id=self.job.employee_id, period_month=supplement_month,
            source_system_code="FINANCE", source_record_key="confirmed-zero-social", source_version_key="1", personal_amount="0")
        social = confirm_social_input(social.pk)
        later_tax = record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint,
                                        tax_amount="1.23", source=FeedbackSource("FINANCE", "supplement-tax", "1"))
        with self.assertRaises(ValidationError):
            confirm_payroll_net(row.pk, social_input_id=social.pk, tax_input_id=later_tax.pk)
        row = confirm_payroll_net(row.pk, social_input_id=social.pk, tax_input_id=later_tax.pk,
                                  personal_social_amount="0", social_allocation_note="财务已确认本次个人社保为零")
        self.assertEqual(payroll_amounts(row)["net_amount"], "72.02")
        # 离职后的补差无当月任职，仍可按冻结任职回读这张个人实缴为零的账单。
        from apps.core.models import User
        from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
        from apps.rbac.services.catalog import synchronize_catalog
        from apps.rbac.services.registry import get_catalog
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            admin = User.objects.create_superuser("supplement_reader", PASSWORD, must_change_password=False)
            synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
            sign_in(self.client, admin.username)
        with patch("apps.hr.workbench_actions.timezone.localdate", return_value=supplement_month):
            detail = self.client.get(f"/api/hr/payroll/{row.pk}/").json()
        self.assertNotIn("adopted_wages", detail)
        self.assertEqual(detail["adopted_social_bill"]["personal"], "0.00")
        self.assertIsNone(detail["adopted_social_bill"]["employer"])
        close_payroll_batch(correction.pk)
        original.refresh_from_db()
        self.assertEqual(payroll_amounts(original), original_payload)


class ConcurrentPayrollConfirmationTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_only_one_overlapping_batch_can_confirm_gross(self):
        fixture = PayrollTests("test_adjacent_full_payroll_periods_do_not_conflict")
        fixture.setUp()
        first = fixture._prepare()
        second = fixture._prepare(fixture._batch("CONCURRENT-ADHOC", batch_kind_code="ADHOC"))
        barrier = Barrier(2)

        def confirm(payroll_id):
            try:
                barrier.wait(timeout=10)
                return confirm_payroll_gross(payroll_id).gross_confirmed_at is not None
            except ValidationError as error:
                self.assertIn("计薪期间已进入其他工资批次", str(error))
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(confirm, (first.pk, second.pk))), [False, True])
