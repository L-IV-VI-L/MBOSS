"""验证应发交接 CSV 的资格、批次版本及文本保护。"""

import csv
import re
from base64 import b64encode
from datetime import date
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from apps.hr.models import Assignment, PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, open_pending_payroll, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_exports import export_payroll_gross_handoff_csv, get_payroll_gross_handoff_status
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="export-test", MBOSS_PAYROLL_KEYS={"export-test": b64encode(b"x" * 32).decode()})
class PayrollGrossExportTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        department = Department.objects.create(code="EXP", name="应发交接样例部门")
        self.assignment = AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR)
        self.batch = self._batch("EXPORT-202611")

    def _batch(self, code, **revision):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, **revision)

    def _employee(self, employee_no):
        return hire_employee(full_name="应发交接样例人员", employee_no=employee_no, hired_on=self.month, assignment=self.assignment)

    def _attendance(self, job):
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "1234.56", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"export-wage-{job.pk}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        return confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", f"export-attendance-{job.pk}", "1"),
            unit_code="DAY", required_units="24", credited_units="24",
        ).pk)

    def _prepare(self, job, attendance, *, batch=None, **facts):
        return prepare_payroll(batch_id=(batch or self.batch).pk, employment_id=job.pk, attendance_id=attendance.pk, **facts)

    def _read_csv(self, batch):
        contents = export_payroll_gross_handoff_csv(batch_id=batch.pk)
        return contents, list(csv.DictReader(StringIO(contents.decode("utf-8-sig"), newline="")))

    def test_only_an_entire_batch_with_frozen_gross_is_eligible(self):
        self.assertEqual(get_payroll_gross_handoff_status(batch_id=self.batch.pk)["status_code"], "EMPTY")
        with self.assertRaisesMessage(ValidationError, "没有工资记录"):
            export_payroll_gross_handoff_csv(batch_id=self.batch.pk)
        job = self._employee("000123")
        trial = self._prepare(job, self._attendance(job))
        with self.assertRaisesMessage(ValidationError, "逐条确认应发"):
            export_payroll_gross_handoff_csv(batch_id=self.batch.pk)
        confirmed = confirm_payroll_gross(trial.pk)
        self.assertEqual(confirmed.status_code, RecordStatus.DRAFT)
        self.assertTrue(get_payroll_gross_handoff_status(batch_id=self.batch.pk)["can_export"])
        other = self._employee("000124")
        open_pending_payroll(batch_id=self.batch.pk, employee_id=other.employee_id)
        status = get_payroll_gross_handoff_status(batch_id=self.batch.pk)
        self.assertEqual((status["record_count"], status["pending_count"], status["status_code"], status["can_export"]), (2, 1, "PENDING", False))
        with self.assertRaisesMessage(ValidationError, "逐条确认应发"):
            export_payroll_gross_handoff_csv(batch_id=self.batch.pk)
        PayrollBatch.objects.filter(pk=self.batch.pk).update(status_code=RecordStatus.VOID)
        self.assertEqual(get_payroll_gross_handoff_status(batch_id=self.batch.pk)["status_code"], "VOID")
        with self.assertRaisesMessage(ValidationError, "作废"):
            export_payroll_gross_handoff_csv(batch_id=self.batch.pk)

    def test_selecting_historical_batch_keeps_frozen_version_and_minimal_fields(self):
        job = self._employee("000123")
        attendance = self._attendance(job)
        original = confirm_payroll_gross(self._prepare(job, attendance).pk)
        first, first_rows = self._read_csv(self.batch)
        self.assertTrue(first.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(first.endswith(b"\r\n"))
        self.assertEqual(first_rows, [{
            "batch_id": str(self.batch.pk), "batch_code": self.batch.batch_code, "batch_revision": "1", "batch_kind_code": "REGULAR",
            "period_month": "2026-11-01", "payroll_record_id": str(original.pk), "employment_id": str(job.pk), "employee_no": "000123",
            "currency_code": "CNY", "gross_amount": "1234.56", "gross_fingerprint": original.gross_fingerprint,
        }])
        social = confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, source_system_code="FINANCE",
            source_record_key="export-social", source_version_key="1", personal_amount="25.00", employer_amount="50.00",
        ).pk)
        tax = record_tax_feedback(payroll_id=original.pk, gross_fingerprint=original.gross_fingerprint, tax_amount="15.00",
                                  source=FeedbackSource("FINANCE", "export-tax", "1"))
        confirm_payroll_net(original.pk, social_input_id=social.pk, tax_input_id=tax.pk)
        close_payroll_batch(self.batch.pk)
        self.assertEqual(self._read_csv(self.batch)[0], first)

        revised = self._batch(self.batch.batch_code, supersedes_id=self.batch.pk, change_reason="财务交接核对新版")
        self.assertEqual(get_payroll_gross_handoff_status(batch_id=self.batch.pk), {
            "batch_id": self.batch.pk, "batch_code": self.batch.batch_code, "batch_revision": 1, "period_month": "2026-11-01",
            "current": False, "record_count": 1, "pending_count": 0, "status_code": "READY", "can_export": True,
        })
        self.assertTrue(get_payroll_gross_handoff_status(batch_id=revised.pk)["current"])
        with self.assertRaisesMessage(ValidationError, "没有工资记录"):
            export_payroll_gross_handoff_csv(batch_id=revised.pk)
        reward = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=job.pk, period_month=self.month, category_code="REWARD", amount="10.00", reason="核定金额",
            source=FeedbackSource("MANUAL", "export-reward", "1"),
        ).pk)
        new_result = confirm_payroll_gross(self._prepare(job, attendance, batch=revised, adjustment_ids=[reward.pk]).pk)
        _, new_rows = self._read_csv(revised)
        self.assertEqual(new_rows[0]["batch_revision"], "2")
        self.assertEqual(new_rows[0]["payroll_record_id"], str(new_result.pk))
        self.assertEqual(new_rows[0]["gross_fingerprint"], new_result.gross_fingerprint)
        self.assertNotEqual(new_result.gross_fingerprint, original.gross_fingerprint)
        self.assertEqual(new_rows[0]["gross_amount"], "1244.56")
        self.assertEqual(self._read_csv(self.batch)[0], first)

    def test_control_characters_and_formula_prefixes_stay_in_one_text_cell(self):
        batch = self._batch("\ufeff@SUM(1,2)")
        employee_no = '\u200b\t＝SUM(1,2),"引号"\r\n@NEXT'
        job = self._employee(employee_no)
        record = confirm_payroll_gross(self._prepare(job, self._attendance(job), batch=batch).pk)
        _, rows = self._read_csv(batch)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["batch_code"], "'" + batch.batch_code)
        self.assertEqual(rows[0]["employee_no"], "'" + employee_no)
        self.assertEqual(rows[0]["payroll_record_id"], str(record.pk))
        self.assertEqual(rows[0]["gross_amount"], "1234.56")

    def test_corrupt_ciphertext_cannot_be_delivered_even_when_marked_frozen(self):
        job = self._employee("EXP10")
        record = confirm_payroll_gross(self._prepare(job, self._attendance(job)).pk)
        PayrollRecord.objects.filter(pk=record.pk).update(amount_ciphertext=b"invalid")
        self.assertTrue(get_payroll_gross_handoff_status(batch_id=self.batch.pk)["can_export"])
        with self.assertRaisesMessage(ValidationError, "薪资敏感数据当前无法安全处理"):
            export_payroll_gross_handoff_csv(batch_id=self.batch.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_delivers_no_store_attachment_only_in_local_isolated_database(self):
        job = self._employee("000123")
        trial = self._prepare(job, self._attendance(job))
        url = f"/api/preview/payroll/batches/{self.batch.pk}/gross-handoff"
        configured_name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured_name))):
            response = self.client.get(url + ".csv")
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("Content-Disposition", response)
            confirm_payroll_gross(trial.pk)
            status = self.client.get(url + "/")
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()["can_export"])
            self.assertNotIn("gross_amount", status.json())
            response = self.client.get(url + ".csv")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
            self.assertEqual(response["Content-Disposition"], f'attachment; filename="payroll-gross-{self.batch.pk}.csv"')
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.content, self._read_csv(self.batch)[0])
            self.assertEqual(self.client.get(url + ".csv", REMOTE_ADDR="192.0.2.12").status_code, 404)
            with override_settings(MBOSS_BUSINESS_PREVIEW=False):
                self.assertEqual(self.client.get(url + ".csv").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            self.assertEqual(self.client.get(url + ".csv").status_code, 404)
