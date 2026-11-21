"""核对已封账实发 CSV 的资格、固定字段及整份失败行为。"""

import csv
import re
from base64 import b64encode
from datetime import date
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, prepare_payroll, record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_net_archive import NET_ARCHIVE_FIELDS, export_payroll_net_archive_csv, get_payroll_net_archive_status


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="archive-test", MBOSS_PAYROLL_KEYS={"archive-test": b64encode(b"n" * 32).decode()})
class PayrollNetArchiveTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def _batch(self, code="NET-ARCHIVE", **kwargs):
        return create_payroll_batch(batch_code=code, period_month=self.month,
                                    business_period_start=self.month, business_period_end=self.end, **kwargs)

    def _trial(self, batch, number="000042", amount="600", personal="35"):
        job = hire_employee(
            full_name=f"不进入文件的姓名 {number}", employee_no=number, hired_on=self.month,
            assignment=AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR),
        )
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": amount, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"net-archive-wage-{job.pk}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", f"net-archive-attendance-{job.pk}", "1"),
            unit_code="DAY", required_units="20", credited_units="20", confirm=True,
        )
        social = confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, personal_amount=personal, employer_amount="0",
            source_system_code="FINANCE", source_record_key=f"net-archive-social-{job.pk}", source_version_key="1",
        ).pk)
        return prepare_payroll(batch_id=batch.pk, employment_id=job.pk, attendance_id=attendance.pk), social

    def _tax(self, row, amount, previous=None):
        return record_tax_feedback(
            payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount=amount,
            source=FeedbackSource("FINANCE", f"net-archive-tax-{row.pk}", "2" if previous else "1"),
            supersedes_id=previous.pk if previous else None, correction_reason="晚到税额修订" if previous else "",
        )

    def _freeze(self, trial, social, amount="0"):
        gross = confirm_payroll_gross(trial.pk)
        tax = self._tax(gross, amount)
        return confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=social.pk), tax

    def _rows(self, content):
        self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", content)
        reader = csv.DictReader(StringIO(content.decode("utf-8-sig")))
        self.assertEqual(tuple(reader.fieldnames), NET_ARCHIVE_FIELDS)
        return list(reader)

    def test_requires_complete_nonempty_sealed_batch_and_keeps_confirmed_zero(self):
        batch = self._batch()
        self.assertEqual(get_payroll_net_archive_status(batch_id=batch.pk)["status_code"], "EMPTY")
        with self.assertRaises(ValidationError):
            export_payroll_net_archive_csv(batch_id=batch.pk)
        first, first_social = self._trial(batch, amount="0", personal="0")
        second, second_social = self._trial(batch, "000043")
        first, _ = self._freeze(first, first_social)
        status = get_payroll_net_archive_status(batch_id=batch.pk)
        self.assertEqual((status["status_code"], status["record_count"], status["pending_count"]), ("PENDING", 2, 1))
        second, _ = self._freeze(second, second_social, "15.20")
        self.assertEqual(get_payroll_net_archive_status(batch_id=batch.pk)["status_code"], "UNCLOSED")
        with self.assertRaisesMessage(ValidationError, "请先封账"):
            export_payroll_net_archive_csv(batch_id=batch.pk)
        closed = close_payroll_batch(batch.pk)
        content = export_payroll_net_archive_csv(batch_id=batch.pk)
        rows = self._rows(content)
        self.assertEqual([row["payroll_record_id"] for row in rows], [str(first.pk), str(second.pk)])
        self.assertEqual([row["employee_no"] for row in rows], ["000042", "000043"])
        self.assertEqual([row["net_amount"] for row in rows], ["0.00", "549.80"])
        self.assertEqual([row["closed_at"] for row in rows], [closed.closed_at.isoformat()] * 2)
        for confidential in ("不进入文件的姓名", "employee_name", "gross_fingerprint", "account", "payment_status", "lines"):
            self.assertNotIn(confidential, content.decode())

    def test_historical_archive_unchanged_after_tax_correction_payment_and_successor(self):
        batch = self._batch()
        row, social = self._trial(batch)
        row, tax = self._freeze(row, social, "12.34")
        close_payroll_batch(batch.pk)
        original = export_payroll_net_archive_csv(batch_id=batch.pk)
        successor = self._batch(supersedes_id=batch.pk, change_reason="工资批次换版")
        self._tax(row, "15.00", previous=tax)
        record_payment_feedback(
            payroll_id=row.pk, payment_status_code="PAID", occurred_at=timezone.now(), payment_amount="552.66",
            source=FeedbackSource("FINANCE", "net-archive-payment", "1"),
        )
        self.assertFalse(get_payroll_net_archive_status(batch_id=batch.pk)["current"])
        self.assertEqual(export_payroll_net_archive_csv(batch_id=batch.pk), original)
        self.assertEqual(self._rows(original)[0]["tax_amount"], "12.34")
        self.assertEqual(get_payroll_net_archive_status(batch_id=successor.pk)["status_code"], "EMPTY")

    def test_supplement_archive_is_separate_from_original_batch(self):
        batch = self._batch()
        row, social = self._trial(batch, personal="0")
        row, _ = self._freeze(row, social)
        close_payroll_batch(batch.pk)
        correction = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=row.employment_id, period_month=self.month, category_code="CORRECTION", amount="20",
            reason="历史正差核对", source=FeedbackSource("MANUAL", "net-archive-supp", "1"), original_payroll_id=row.pk,
        ).pk)
        supplement = self._batch("NET-SUPP", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        addition = confirm_payroll_gross(prepare_payroll(
            batch_id=supplement.pk, employment_id=row.employment_id, adjustment_ids=[correction.pk],
        ).pk)
        confirm_payroll_net(addition.pk, social_input_id=social.pk, tax_input_id=self._tax(addition, "0").pk,
                            personal_social_amount="0", social_allocation_note="补差社保分额已核定为零")
        close_payroll_batch(supplement.pk)
        supplement_row, = self._rows(export_payroll_net_archive_csv(batch_id=supplement.pk))
        self.assertEqual((supplement_row["batch_kind_code"], supplement_row["net_amount"]), ("SUPPLEMENT", "20.00"))
        original_row, = self._rows(export_payroll_net_archive_csv(batch_id=batch.pk))
        self.assertEqual((original_row["batch_kind_code"], original_row["net_amount"]), ("REGULAR", "600.00"))

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_isolated_download_rejects_entire_corrupt_archive_and_protects_text(self):
        batch = self._batch("=NET")
        first, first_social = self._trial(batch, "000052", personal="0")
        second, second_social = self._trial(batch, "@sample", personal="0")
        self._freeze(first, first_social)
        self._freeze(second, second_social)
        closed = close_payroll_batch(batch.pk)
        root = f"/api/preview/payroll/batches/{batch.pk}"
        endpoint = root + "/net-archive.csv"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            status = self.client.get(root + "/net-archive/")
            self.assertEqual((status.status_code, status.json()["status_code"], status["Cache-Control"]), (200, "READY", "no-store"))
            response = self.client.get(endpoint)
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"payroll-net-archive-{batch.pk}.csv", response["Content-Disposition"])
            self.assertIn("no-store", response["Cache-Control"])
            rows = self._rows(response.content)
            self.assertEqual((rows[0]["batch_code"], rows[1]["employee_no"]), ("'=NET", "'@sample"))
            PayrollBatch.objects.filter(pk=batch.pk).update(input_manifest_digest="f" * 64)
            with self.assertRaisesMessage(ValidationError, "封账清单无法核对"):
                export_payroll_net_archive_csv(batch_id=batch.pk)
            PayrollBatch.objects.filter(pk=batch.pk).update(input_manifest_digest=closed.input_manifest_digest)
            PayrollRecord.objects.filter(pk=second.pk).update(net_ciphertext=b"malformed")
            failed = self.client.get(endpoint)
            self.assertEqual(failed.status_code, 400)
            self.assertNotIn("Content-Disposition", failed)
            self.assertNotIn(b"000052", failed.content)
            self.assertEqual(self.client.get(endpoint, REMOTE_ADDR="192.0.2.12").status_code, 404)
            PayrollBatch.objects.filter(pk=batch.pk).update(closed_at=None, status_code=RecordStatus.VOID)
            self.assertEqual(self.client.get(root + "/net-archive/").json()["status_code"], "VOID")
