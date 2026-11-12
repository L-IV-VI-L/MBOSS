"""核对封账单段出勤补差、累计采用、历史及边界。"""

import re
from base64 import b64encode
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from apps.hr.models import Assignment, PayrollAdjustment, PayrollBatch, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, _open, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_attendance_corrections import (
    ATTENDANCE_DELTA_SOURCE, attendance_correction_needs_review, attendance_correction_snapshot,
    list_attendance_correction_lines, record_attendance_correction, review_attendance_correction,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department


NOVEMBER = date(2026, 11, 1)
DECEMBER = date(2026, 12, 1)
JANUARY = date(2027, 1, 1)
FEBRUARY = date(2027, 2, 1)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="attendance-delta-test",
                   MBOSS_PAYROLL_KEYS={"attendance-delta-test": b64encode(b"a" * 32).decode()})
class AttendancePayrollCorrectionTests(TestCase):
    def setUp(self):
        department = Department.objects.create(code="ATTC", name="出勤补差样例")
        self.job = hire_employee(full_name="出勤补差样例人员", employee_no="ATTC001", hired_on=NOVEMBER,
                                 assignment=AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR))
        self.standard = self._wage()
        self.attendance = self._attendance("10")
        self.batch = self._batch("ATTENDANCE-202611", NOVEMBER, DECEMBER, kind=PayrollBatch.Kind.REGULAR)
        initial = prepare_payroll(batch_id=self.batch.pk, employment_id=self.job.pk, attendance_id=self.attendance.pk)
        self.original = self._seal_and_close(initial, self.batch, personal="30.00", tax="20.00")
        self.line = self.original.lines.get(line_code="ATTENDANCE")

    def _wage(self, *, base="6000.00", previous=None):
        draft = record_wage_standard(
            employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=NOVEMBER,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": base, "attendance_policy_code": "PRORATE"},
                   {"item_code": "FIXED", "item_name_snapshot": "固定补贴", "amount": "100.00", "attendance_policy_code": "NOT_PRORATE"}],
            source_system_code="MANUAL", source_record_key="attc-wage", source_version_key="2" if previous else "1",
            supersedes_id=previous.pk if previous else None, change_reason="复核工资标准" if previous else None,
        )
        return confirm_wage_standard(draft.pk)

    def _attendance(self, credited, *, previous=None, unit="DAY", confirm=True):
        revision = previous.revision_no + 1 if previous else 1
        row = record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=NOVEMBER,
            source=AttendanceSource("MANUAL", "attc-attendance", str(revision)), unit_code=unit, required_units="20", credited_units=credited,
            supersedes_id=previous.pk if previous else None, adjustment_reason="按原出勤重新核对" if previous else None,
        )
        return confirm_attendance_month(row.pk) if confirm else row

    def _batch(self, code, month, end, *, kind=PayrollBatch.Kind.SUPPLEMENT, previous=None):
        return create_payroll_batch(batch_code=code, period_month=month, business_period_start=month, business_period_end=end,
                                    batch_kind_code=kind, supersedes_id=previous.pk if previous else None,
                                    change_reason="更正工资批次" if previous else "")

    def _seal_and_close(self, payroll, batch, *, personal="0.00", tax="0.00"):
        gross = confirm_payroll_gross(payroll.pk)
        social = confirm_social_input(record_social_input(
            employee_id=self.job.employee_id, period_month=batch.period_month, source_system_code="FINANCE",
            source_record_key=f"attc-social-{batch.period_month.isoformat()}", source_version_key="1",
            personal_amount=personal, employer_amount="0.00",
        ).pk)
        tax_input = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount=tax,
                                        source=FeedbackSource("FINANCE", f"attc-tax-{gross.pk}", "1"))
        fields = {} if batch.batch_kind_code == PayrollBatch.Kind.REGULAR else {
            "personal_social_amount": personal, "social_allocation_note": "按独立补差确认个人社保金额",
        }
        net = confirm_payroll_net(gross.pk, social_input_id=social.pk, tax_input_id=tax_input.pk, **fields)
        close_payroll_batch(batch.pk)
        return net

    def _review(self):
        return review_attendance_correction(self.line.pk)

    def _register(self, review, *, month=DECEMBER, reason="核对原出勤与确认更正", replace=None, void=False):
        return record_attendance_correction(original_line_id=self.line.pk, period_month=month, reason=reason,
                                            preview_token=review.preview_token, replace_pending_id=replace, void_pending=void)

    def _supplement(self, adjustment, batch):
        return prepare_payroll(batch_id=batch.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])

    def test_actual_separate_closed_adoption_and_later_delta_use_the_cumulative_baseline(self):
        original_fingerprint = self.original.gross_fingerprint
        original_net, original_tax_id = bytes(self.original.net_ciphertext), self.original.adopted_tax_id
        v2_draft = self._attendance("12", previous=self.attendance, confirm=False)
        self.assertFalse(list_attendance_correction_lines(NOVEMBER).exists())
        with self.assertRaisesMessage(ValidationError, "先确认同一任用"):
            self._review()
        v2 = confirm_attendance_month(v2_draft.pk)
        self.assertEqual(list(list_attendance_correction_lines(NOVEMBER).values_list("pk", flat=True)), [self.line.pk])
        review = self._review()
        self.assertEqual((review.original.pk, review.revised.pk, review.baseline_amount, review.revised_amount, review.delta),
                         (self.attendance.pk, v2.pk, Decimal("3100.00"), Decimal("3700.00"), Decimal("600.00")))
        correction = self._register(review)
        self.assertEqual((correction.status_code, correction.source_system_code), (RecordStatus.DRAFT, ATTENDANCE_DELTA_SOURCE))
        self.assertEqual(self._register(review).pk, correction.pk)
        with self.assertRaisesMessage(ValidationError, "已有不同内容"):
            self._register(review, reason="同请求改变说明")
        with self.assertRaisesMessage(ValidationError, "已有出勤补差依据"):
            self._batch(self.batch.batch_code, NOVEMBER, DECEMBER, kind=PayrollBatch.Kind.REGULAR, previous=self.batch)
        correction = confirm_payroll_adjustment(correction.pk)
        regular = self._batch("WRONG-BATCH", DECEMBER, JANUARY, kind=PayrollBatch.Kind.REGULAR)
        with self.assertRaisesMessage(ValidationError, "须采用独立补差批次"):
            self._supplement(correction, regular)
        supplement = self._batch("ATTENDANCE-DELTA-01", DECEMBER, JANUARY)
        trial = self._supplement(correction, supplement)
        self.assertEqual(_open(trial)["gross_amount"], "600.00")
        adopted = confirm_payroll_gross(trial.pk)
        self.assertTrue(self._review().waiting_for_payroll)
        self.assertFalse(self._review().can_submit)
        self.assertFalse(self._review().can_void_pending)
        self.assertEqual(adopted.lines.get().source_snapshot["revised_attendance_id"], v2.pk)
        duplicate = self._batch("ATTENDANCE-DELTA-DUPLICATE", DECEMBER, JANUARY)
        with self.assertRaisesMessage(ValidationError, "已计入有效工资批次"):
            self._supplement(correction, duplicate)
        self._seal_and_close(adopted, supplement)
        settled = self._review()
        self.assertEqual((settled.baseline_attendance_id, settled.baseline_amount, settled.delta, settled.can_submit),
                         (v2.pk, Decimal("3700.00"), Decimal("0.00"), False))
        self.assertEqual(attendance_correction_snapshot(correction)["fixed_amount"], "100.00")
        with self.assertRaisesMessage(ValidationError, "已有出勤补差依据"):
            self._batch(supplement.batch_code, DECEMBER, JANUARY, previous=supplement)

        v3 = self._attendance("11", previous=v2)
        negative = self._review()
        self.assertEqual(negative.delta, Decimal("-300.00"))
        self.assertFalse(negative.can_submit)
        with self.assertRaises(ValidationError):
            self._register(negative)
        v4 = self._attendance("13", previous=v3)
        final = self._review()
        self.assertEqual((final.revised.pk, final.delta, final.minimum_period_month), (v4.pk, Decimal("300.00"), DECEMBER))
        with self.assertRaises(ValidationError):
            self._register(final, month=NOVEMBER)
        next_adjustment = self._register(final, month=JANUARY)
        self.assertEqual(_open(next_adjustment)["baseline_attendance_id"], v2.pk)
        self.assertEqual(_open(next_adjustment)["amount"], "300.00")
        second_supplement = self._batch("ATTENDANCE-DELTA-02", JANUARY, FEBRUARY)
        next_adjustment = confirm_payroll_adjustment(next_adjustment.pk)
        self._seal_and_close(self._supplement(next_adjustment, second_supplement), second_supplement)
        self.assertEqual((self._review().baseline_amount, self._review().delta), (Decimal("4000.00"), Decimal("0.00")))
        self.assertEqual(PayrollAdjustment.objects.count(), 2)
        self.original.refresh_from_db()
        self.assertEqual((self.original.gross_fingerprint, bytes(self.original.net_ciphertext), self.original.adopted_tax_id),
                         (original_fingerprint, original_net, original_tax_id))

    def test_existing_draft_and_confirmation_recheck_changed_attendance_before_freezing(self):
        v2 = self._attendance("12", previous=self.attendance)
        adjustment = confirm_payroll_adjustment(self._register(self._review()).pk)
        supplement = self._batch("STALE-ATTENDANCE-DELTA", DECEMBER, JANUARY)
        trial = self._supplement(adjustment, supplement)
        self._attendance("13", previous=v2)
        self.assertTrue(attendance_correction_needs_review(adjustment))
        with self.assertRaisesMessage(ValidationError, "请重新核对"):
            self._supplement(adjustment, supplement)
        with self.assertRaisesMessage(ValidationError, "请重新核对"):
            confirm_payroll_gross(trial.pk)
        review = self._review()
        self.assertEqual(review.pending.pk, adjustment.pk)
        self.assertFalse(review.pending_is_current)
        with self.assertRaises(ValidationError):
            self._register(review)
        replacement = self._register(review, replace=adjustment.pk)
        self.assertEqual((replacement.supersedes_id, _open(replacement)["amount"]), (adjustment.pk, "900.00"))
        confirm_payroll_adjustment(replacement.pk)
        new_batch = self._batch(supplement.batch_code, DECEMBER, JANUARY, previous=supplement)
        refreshed = self._supplement(replacement, new_batch)
        self.assertEqual(_open(confirm_payroll_gross(refreshed.pk))["gross_amount"], "900.00")

    def test_mismatched_unit_and_changed_wage_standard_require_separate_review(self):
        v2 = self._attendance("12", previous=self.attendance, unit="HOUR")
        with self.assertRaisesMessage(ValidationError, "沿用原计薪单位"):
            self._review()
        self._attendance("12", previous=v2)
        self._wage(base="9000.00", previous=self.standard)
        with self.assertRaisesMessage(ValidationError, "工资标准或工资分段已有变动"):
            self._review()
        self.assertFalse(PayrollAdjustment.objects.exists())

    def test_manual_ambiguous_correction_blocks_registration_and_reserved_source(self):
        self._attendance("12", previous=self.attendance)
        with self.assertRaisesMessage(ValidationError, "须从原工资出勤行生成"):
            record_payroll_adjustment(employment_id=self.job.pk, period_month=DECEMBER, category_code="CORRECTION", amount="6.00",
                                      reason="绕过原工资行", source=FeedbackSource(ATTENDANCE_DELTA_SOURCE, "x", "1"),
                                      original_payroll_id=self.original.pk)
        record_payroll_adjustment(employment_id=self.job.pk, period_month=DECEMBER, category_code="CORRECTION", amount="6.00",
                                  reason="旧差额来源未归类", source=FeedbackSource("MANUAL", "existing", "1"),
                                  original_payroll_id=self.original.pk)
        review = self._review()
        self.assertEqual((review.manual_corrections, review.delta, review.can_submit), (1, Decimal("600.00"), False))
        with self.assertRaises(ValidationError):
            self._register(review)

    def test_void_pending_revision_keeps_signed_review_and_can_resume_same_baseline(self):
        v2 = self._attendance("12", previous=self.attendance)
        pending = self._register(self._review())
        v3 = self._attendance("9", previous=v2)
        negative = self._review()
        self.assertEqual((negative.delta, negative.can_submit, negative.can_void_pending), (Decimal("-300.00"), False, True))
        with self.assertRaises(ValidationError):
            self._register(negative, replace=pending.pk)
        with self.assertRaises(ValidationError):
            self._register(negative, month=JANUARY, replace=pending.pk, void=True)
        voided = self._register(negative, replace=pending.pk, void=True)
        self.assertEqual((voided.status_code, voided.revision_no, voided.supersedes_id, _open(voided)["amount"],
                          _open(voided)["reviewed_delta_amount"]), (RecordStatus.VOID, 2, pending.pk, "0.00", "-300.00"))
        self.assertEqual(self._register(negative, replace=pending.pk, void=True).pk, voided.pk)
        with self.assertRaises(ValidationError):
            confirm_payroll_adjustment(voided.pk)

        v4 = self._attendance("13", previous=v3)
        positive = self._review()
        self.assertIsNone(positive.pending)
        self.assertEqual((positive.revised.pk, positive.delta), (v4.pk, Decimal("900.00")))
        resumed = self._register(positive)
        self.assertEqual((resumed.adjustment_key, resumed.revision_no, resumed.supersedes_id), (pending.adjustment_key, 3, voided.pk))
        self.assertEqual(self._register(positive).pk, resumed.pk)
        resumed = confirm_payroll_adjustment(resumed.pk)
        supplement = self._batch("RESUMED-ATTENDANCE-DELTA", DECEMBER, JANUARY)
        self._seal_and_close(self._supplement(resumed, supplement), supplement)
        self.assertEqual((self._review().baseline_attendance_id, self._review().delta), (v4.pk, Decimal("0.00")))
        with self.assertRaisesMessage(ValidationError, "已有出勤补差依据"):
            self._batch(self.batch.batch_code, NOVEMBER, DECEMBER, kind=PayrollBatch.Kind.REGULAR, previous=self.batch)

    def test_only_void_and_replaced_pending_versions_do_not_block_original_batch_revision(self):
        v2 = self._attendance("12", previous=self.attendance)
        pending = self._register(self._review())
        self._attendance("10", previous=v2)
        zero = self._review()
        self.assertTrue(zero.can_void_pending)
        voided = self._register(zero, replace=pending.pk, void=True)
        new_batch = self._batch(self.batch.batch_code, NOVEMBER, DECEMBER, kind=PayrollBatch.Kind.REGULAR, previous=self.batch)
        self.assertEqual(new_batch.supersedes_id, self.batch.pk)
        self.assertEqual(self._register(zero, replace=pending.pk, void=True).pk, voided.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_labels_stale_adjustment_and_preserves_adopted_history(self):
        v2 = self._attendance("12", previous=self.attendance)
        base = "/api/preview/payroll/attendance-corrections/"
        review_url = base + f"{self.line.pk}/review/"
        context_url = "/api/preview/payroll/"
        configured_name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured_name))):
            options = self.client.get(base, {"period_month": NOVEMBER.isoformat()})
            self.assertEqual(options.status_code, 200)
            self.assertEqual(options.json()["items"][0]["id"], self.line.pk)
            response = self.client.get(review_url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            initial = response.json()
            self.assertEqual((initial["original_payroll_id"], initial["revised_attendance_id"], initial["delta_amount"]),
                             (self.original.pk, v2.pk, "600.00"))
            original = {"original_line_id": self.line.pk, "period_month": DECEMBER.isoformat(), "reason": "确认原出勤变动",
                        "preview_token": initial["preview_token"]}
            bad = {"employment_id": self.job.pk, "period_month": DECEMBER.isoformat(), "category_code": "CORRECTION",
                   "amount": "600.00", "reason": "不能伪造结构化来源", "source_record_key": f"PAYROLL-ATTENDANCE:{self.line.pk}",
                   "source_version_key": "1", "source_system_code": ATTENDANCE_DELTA_SOURCE, "original_payroll_id": self.original.pk}
            self.assertEqual(self.client.post(context_url + "adjustments/", bad, content_type="application/json").status_code, 400)
            self.assertFalse(PayrollAdjustment.objects.exists())
            registered = self.client.post(base, original, content_type="application/json")
            self.assertEqual(registered.status_code, 201)
            first_id = registered.json()["id"]
            pending = self.client.get(review_url).json()
            self.assertEqual((pending["pending_id"], pending["pending_period_month"], pending["pending_is_current"]),
                             (first_id, DECEMBER.isoformat(), True))
            self.assertFalse(pending["can_void_pending"])

            v3 = self._attendance("13", previous=v2)
            options = self.client.get(context_url, {"period_month": DECEMBER.isoformat()}).json()["adjustments"]
            self.assertEqual((options[0]["label"], options[0]["needs_review"], options[0]["current"]), ("出勤更正补差 · V1", True, False))
            self.assertEqual(self.client.post(context_url + f"adjustments/{first_id}/confirm/", {}, content_type="application/json").status_code, 400)
            latest = self.client.get(review_url).json()
            replacement = self.client.post(base, {**original, "preview_token": latest["preview_token"], "replace_pending_id": first_id},
                                           content_type="application/json")
            self.assertEqual(replacement.status_code, 201)
            correction = confirm_payroll_adjustment(replacement.json()["id"])
            supplement = self._batch("HTTP-ATTENDANCE-DELTA", DECEMBER, JANUARY)
            adopted = self._seal_and_close(self._supplement(correction, supplement), supplement)
            self._attendance("14", previous=v3)
            response = self.client.get(context_url + f"{adopted.pk}/")
            self.assertEqual(response.status_code, 200)
            detail = response.json()
            snapshot = detail["attendance_corrections"][0]
            self.assertEqual((snapshot["original_attendance_id"], snapshot["revised_attendance_id"], snapshot["amount"]),
                             (self.attendance.pk, v3.pk, "900.00"))
            self.assertEqual(detail["lines"][0]["source"]["revised_attendance_id"], v3.pk)
            self.assertEqual(detail["record"]["net_amount"], "900.00")
            self.assertEqual(self.client.get(review_url, REMOTE_ADDR="192.0.2.12").status_code, 404)
