"""验证可打印工资核对单的冻结来源、历史、金额校验及隔离边界。"""

import json
import re
from base64 import b64encode
from datetime import date
from hashlib import sha256
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.models import Assignment, Employee, PayrollBatch, PayrollLine, PayrollRecord, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, _open, _seal, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, prepare_payroll, record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_slip import get_payroll_slip
from apps.org.models import Department


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="slip-test", MBOSS_PAYROLL_KEYS={"slip-test": b64encode(b"s" * 32).decode()})
class PayrollSlipTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        self.department = Department.objects.create(code="SLIP", name="原工资部门")
        self.job = hire_employee(full_name="工资核对样例", employee_no="000051", hired_on=self.month,
                                 assignment=AssignmentDetails(self.department.pk, "运营", Assignment.EmploymentType.REGULAR))
        self.batch = self._batch("SLIP-202611")

    def _batch(self, code, *, previous=None, kind=PayrollBatch.Kind.REGULAR):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, batch_kind_code=kind, supersedes_id=previous.pk if previous else None,
                                    change_reason="确认工资更正" if previous else "")

    def _draft(self, *, adjustments=(), amount="600.00"):
        wage = record_wage_standard(
            employee_id=self.job.employee_id, employment_id=self.job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": amount, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="slip-wage", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = confirm_attendance_month(record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", "slip-attendance", "1"), unit_code="DAY", required_units="20", credited_units="20",
        ).pk)
        return prepare_payroll(batch_id=self.batch.pk, employment_id=self.job.pk, attendance_id=attendance.pk, adjustment_ids=adjustments)

    def _social(self, personal="35.00"):
        return confirm_social_input(record_social_input(
            employee_id=self.job.employee_id, period_month=self.month, source_system_code="FINANCE", source_record_key="slip-social",
            source_version_key="1", personal_amount=personal, employer_amount="50.00",
        ).pk)

    def _tax(self, row, amount="12.34", previous=None):
        return record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount=amount,
                                   source=FeedbackSource("FINANCE", f"slip-tax-{row.pk}", "2" if previous else "1"),
                                   supersedes_id=previous.pk if previous else None, correction_reason="税额更正" if previous else "")

    def _confirm_net(self, row, tax, social, **kwargs):
        return confirm_payroll_net(row.pk, tax_input_id=tax.pk, social_input_id=social.pk, **kwargs)

    def _adjustment(self, code, amount, *, original=None):
        return confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=self.job.pk, period_month=self.month, category_code=code, amount=amount, reason="已核对调整依据",
            source=FeedbackSource("MANUAL", f"slip-adjustment-{code}", "1"), original_payroll_id=original.pk if original else None,
        ).pk)

    def _payment(self, row, state, *, amount=None, previous=None):
        return record_payment_feedback(
            payroll_id=row.pk, payment_status_code=state, occurred_at=timezone.now(), payment_amount=amount,
            source=FeedbackSource("FINANCE", f"slip-payment-{row.pk}", "2" if previous else "1"),
            supersedes_id=previous.pk if previous else None, correction_reason="回执更新" if previous else "",
        )

    def test_frozen_snapshot_signed_actual_lines_and_unchanged_fingerprint(self):
        reward, penalty = self._adjustment("REWARD", "25.00"), self._adjustment("PENALTY", "-20.00")
        draft = self._draft(adjustments=[reward.pk, penalty.pk])
        line_hashes = [[line.pk, sha256(bytes(line.amount_ciphertext)).hexdigest()] for line in draft.lines.all()]
        old_parts = [draft.pk, self.batch.pk, self.batch.revision_no, self.job.pk, "000051", "CNY", draft.key_version,
                     sha256(bytes(draft.amount_ciphertext)).hexdigest(), line_hashes]
        legacy_digest = sha256(json.dumps(old_parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        frozen = confirm_payroll_gross(draft.pk)
        self.assertEqual(frozen.gross_fingerprint, legacy_digest)
        repeat = confirm_payroll_gross(draft.pk)
        self.assertEqual((repeat.gross_fingerprint, repeat.gross_confirmed_at), (legacy_digest, frozen.gross_confirmed_at))
        tax = self._tax(frozen)
        self._confirm_net(frozen, tax, self._social())
        self._tax(frozen, "22.34", previous=tax)
        Employee.objects.filter(pk=self.job.employee_id).update(full_name="当前人员名称")
        Department.objects.filter(pk=self.department.pk).update(name="当前部门名称")

        with CaptureQueriesContext(connection) as queries:
            slip = get_payroll_slip(payroll_id=frozen.pk)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertEqual(slip["employee_name"], "工资核对样例")
        self.assertEqual(slip["department_name"], "原工资部门")
        self.assertEqual(slip["employee_no"], "000051")
        self.assertEqual((slip["gross_amount"], slip["personal_social_amount"], slip["tax_amount"], slip["net_amount"]),
                         ("605.00", "35.00", "12.34", "557.66"))
        self.assertEqual(slip["lines"], [
            {"line_no": 1, "category_code": "ATTENDANCE", "amount": "600.00"},
            {"line_no": 2, "category_code": "REWARD", "amount": "25.00"},
            {"line_no": 3, "category_code": "PENALTY", "amount": "-20.00"},
        ])
        self.assertIsNone(slip["closed_at"])
        self.assertIsNone(slip["payment_status_code"])
        self.assertEqual(set(slip), {
            "payroll_id", "employee_name", "employee_no", "department_name", "batch_id", "batch_code", "batch_revision", "batch_kind_code",
            "batch_status_code", "current", "closed_at", "period_month", "business_period_start", "business_period_end", "confirmed_at",
            "currency_code", "gross_amount", "personal_social_amount", "tax_amount", "net_amount", "payment_status_code", "lines",
        })
        closed = close_payroll_batch(self.batch.pk)
        received = self._payment(frozen, "RECEIVED")
        self.assertEqual(get_payroll_slip(payroll_id=frozen.pk)["payment_status_code"], "RECEIVED")
        self._payment(frozen, "PAID", amount="557.66", previous=received)
        latest = get_payroll_slip(payroll_id=frozen.pk)
        self.assertEqual((latest["closed_at"], latest["payment_status_code"], latest["net_amount"]),
                         (closed.closed_at.isoformat(), "PAID", "557.66"))

    def test_exact_historical_version_and_supplement_remain_separate(self):
        draft = self._draft(amount="0.00")
        with self.assertRaisesMessage(ValidationError, "应发和实发均已确认"):
            get_payroll_slip(payroll_id=draft.pk)
        original = confirm_payroll_gross(draft.pk)
        with self.assertRaisesMessage(ValidationError, "应发和实发均已确认"):
            get_payroll_slip(payroll_id=original.pk)
        social = self._social("0.00")
        self._confirm_net(original, self._tax(original, "0.00"), social)
        successor = self._batch(self.batch.batch_code, previous=self.batch)
        correction = self._adjustment("CORRECTION", "20.00", original=original)
        supplemental = self._batch("SLIP-SUPPLEMENT-202611", kind=PayrollBatch.Kind.SUPPLEMENT)
        supplement_row = confirm_payroll_gross(prepare_payroll(
            batch_id=supplemental.pk, employment_id=self.job.pk, adjustment_ids=[correction.pk],
        ).pk)
        self._confirm_net(supplement_row, self._tax(supplement_row, "0.00"), social,
                          personal_social_amount="0.00", social_allocation_note="核定补差不另扣社保")
        original_slip = get_payroll_slip(payroll_id=original.pk)
        self.assertFalse(successor.records.exists())
        self.assertEqual((original_slip["current"], original_slip["batch_revision"], original_slip["net_amount"]), (False, 1, "0.00"))
        supplement_slip = get_payroll_slip(payroll_id=supplement_row.pk)
        self.assertEqual((supplement_slip["batch_kind_code"], supplement_slip["net_amount"]), ("SUPPLEMENT", "20.00"))
        self.assertEqual(supplement_slip["lines"], [{"line_no": 1, "category_code": "CORRECTION", "amount": "20.00"}])
        PayrollBatch.objects.filter(pk=self.batch.pk).update(status_code=RecordStatus.VOID)
        with self.assertRaisesMessage(ValidationError, "应发和实发均已确认"):
            get_payroll_slip(payroll_id=original.pk)

    def test_inconsistent_ciphertext_or_breakdown_fails_closed(self):
        row = confirm_payroll_gross(self._draft().pk)
        confirmed = self._confirm_net(row, self._tax(row), self._social())
        line = confirmed.lines.get()
        original_ciphertext = bytes(line.amount_ciphertext)
        PayrollLine.objects.filter(pk=line.pk).update(amount_ciphertext=b"invalid")
        with self.assertRaisesMessage(ValidationError, "无法安全核对"):
            get_payroll_slip(payroll_id=row.pk)
        PayrollLine.objects.filter(pk=line.pk).update(amount_ciphertext=original_ciphertext, line_code="REWARD")
        with self.assertRaisesMessage(ValidationError, "无法安全核对"):
            get_payroll_slip(payroll_id=row.pk)
        PayrollLine.objects.filter(pk=line.pk).update(line_code="ATTENDANCE")
        # 模拟通过认证但与原扣项不匹配的异常存量实发快照。
        _seal(confirmed, {**_open(confirmed, net=True), "net_amount": "552.67"}, net=True)
        PayrollRecord.objects.filter(pk=row.pk).update(net_ciphertext=confirmed.net_ciphertext, net_key_version=confirmed.net_key_version)
        with self.assertRaisesMessage(ValidationError, "无法安全核对"):
            get_payroll_slip(payroll_id=row.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_only_isolated_confirmed_record_endpoint_returns_no_store(self):
        draft = self._draft()
        url = f"/api/preview/payroll/{draft.pk}/slip/"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            self.assertEqual(self.client.get(url).status_code, 400)
            frozen = confirm_payroll_gross(draft.pk)
            self.assertEqual(self.client.get(url).status_code, 400)
            self._confirm_net(frozen, self._tax(frozen), self._social())
            result = self.client.get(url)
            self.assertEqual(result.status_code, 200)
            self.assertIn("no-store", result["Cache-Control"])
            self.assertEqual(result.json(), get_payroll_slip(payroll_id=frozen.pk))
            self.assertEqual(self.client.get(url, {"employee_id": self.job.employee_id}).status_code, 400)
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.12").status_code, 404)
            with override_settings(MBOSS_BUSINESS_PREVIEW=False):
                self.assertEqual(self.client.get(url).status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            self.assertEqual(self.client.get(url).status_code, 404)
