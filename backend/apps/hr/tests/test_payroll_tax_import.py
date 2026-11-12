"""验证税额批量回填的精确版本、原子性和隔离 HTTP 边界。"""

import csv
import re
from base64 import b64encode
from datetime import date
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.hr.models import Assignment, PayrollBatch, RecordStatus, TaxInput
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, _open, _save_feedback, confirm_payroll_gross, confirm_payroll_net, create_payroll_batch,
    prepare_payroll, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_tax_import import TAX_IMPORT_COLUMNS, commit_payroll_tax_import, preflight_payroll_tax_import
from apps.org.models import Department


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="tax-import-test", MBOSS_PAYROLL_KEYS={"tax-import-test": b64encode(b"t" * 32).decode()})
class PayrollTaxImportTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        self.department = Department.objects.create(code="TAX", name="税额导入样例部门")
        self.batch = self._batch("TAX-IMPORT-202611")

    def _batch(self, code, *, previous=None):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, supersedes_id=previous.pk if previous else None,
                                    change_reason="登记更正版本" if previous else "")

    def _person(self, number):
        job = hire_employee(full_name=f"税额反馈样例 {number}", employee_no=number, hired_on=self.month,
                             assignment=AssignmentDetails(self.department.pk, "运营", Assignment.EmploymentType.REGULAR))
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "600.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"tax-wage-{number}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", f"tax-attendance-{number}", "1"), unit_code="DAY", required_units="20", credited_units="20",
        ).pk)
        return job, attendance

    def _payroll(self, job, attendance, *, batch=None, freeze=True):
        record = prepare_payroll(batch_id=(batch or self.batch).pk, employment_id=job.pk, attendance_id=attendance.pk)
        return confirm_payroll_gross(record.pk) if freeze else record

    def _csv(self, *rows):
        output = StringIO(newline="")
        output.write("\ufeff")
        writer = csv.writer(output)
        writer.writerow(TAX_IMPORT_COLUMNS)
        writer.writerows(rows)
        return output.getvalue()

    def _row(self, payroll, line, *, amount="0", fingerprint=None, previous=None, reason=""):
        return (payroll.pk, payroll.gross_fingerprint if fingerprint is None else fingerprint, line, amount,
                previous.pk if previous is not None else "", reason)

    def _input(self, *rows, batch=None, version="v1"):
        return {"batch_id": (batch or self.batch).pk, "source_record_key": "finance-tax-statement",
                "source_version_key": version, "source_reference": "已确认的财务反馈", "csv_text": self._csv(*rows)}

    def test_read_only_preflight_atomic_commit_zero_and_exact_replay(self):
        first = self._payroll(*self._person("TAX01"))
        second = self._payroll(*self._person("TAX02"))
        inputs = self._input(self._row(first, "finance-line-1"), (), self._row(second, "finance-line-2", amount="5.25"))
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_payroll_tax_import(**inputs)
        self.assertTrue(preview["ok"])
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(TaxInput.objects.exists())
        self.assertEqual([row["line"] for row in preview["rows"]], [2, 4])
        self.assertEqual([row["tax_amount"] for row in preview["rows"]], ["0.00", "5.25"])
        changed = {**inputs, "csv_text": inputs["csv_text"].replace("5.25", "5.26")}
        rejected = commit_payroll_tax_import(**changed, preview_token=preview["preview_token"])
        self.assertIn("重新预检", rejected["file_error"])
        self.assertFalse(TaxInput.objects.exists())
        committed = commit_payroll_tax_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(committed["committed"])
        saved = list(TaxInput.objects.order_by("source_line_key"))
        self.assertEqual([tax.pk for tax in saved], [row["tax_input_id"] for row in committed["rows"]])
        self.assertEqual([(tax.source_system_code, tax.source_line_key, tax.status_code) for tax in saved], [
            ("FINANCE", "finance-line-1", RecordStatus.CONFIRMED), ("FINANCE", "finance-line-2", RecordStatus.CONFIRMED),
        ])
        self.assertEqual(_open(saved[0])["tax_amount"], "0.00")
        self.assertNotIn(b'"tax_amount"', bytes(saved[0].amount_ciphertext))
        replay = commit_payroll_tax_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(replay["committed"])
        self.assertEqual([row["status"] for row in replay["rows"]], ["REUSE", "REUSE"])
        self.assertEqual([row["tax_input_id"] for row in replay["rows"]], [tax.pk for tax in saved])
        self.assertEqual(TaxInput.objects.count(), 2)
        self.assertFalse(preflight_payroll_tax_import(**changed)["ok"])

    def test_requires_one_record_and_line_exact_batch_and_frozen_fingerprint(self):
        first = self._payroll(*self._person("TAX01"))
        second = self._payroll(*self._person("TAX02"))
        other_batch = self._batch("OTHER-TAX")
        outside = self._payroll(*self._person("TAX03"), batch=other_batch)
        draft = self._payroll(*self._person("TAX04"), freeze=False)
        cases = [
            ((self._row(first, "row1"), self._row(first, "row2")), "只能出现一次"),
            ((self._row(first, "ROW"), self._row(second, "row")), "来源行标识须唯一"),
            ((self._row(outside, "outside"),), "不属于所选"),
            ((self._row(draft, "draft", fingerprint="f" * 64),), "已确认应发指纹"),
            ((self._row(first, "wrong", fingerprint="0" * 64),), "已确认应发指纹"),
            ((self._row(first, "blank", amount=""),), "确认零"),
            ((self._row(first, "precise", amount="0.001"),), "两位小数"),
            ((self._row(first, "missing-prior", reason="更正说明"),), "原税额记录 ID"),
            (((first.pk, first.gross_fingerprint, "short"),), "列数"),
        ]
        for rows, message in cases:
            with self.subTest(message=message):
                report = preflight_payroll_tax_import(**self._input(*rows))
                self.assertFalse(report["ok"])
                self.assertIsNone(report["preview_token"])
                self.assertTrue(all(message in row["messages"][0] for row in report["rows"]))
        self.assertFalse(TaxInput.objects.exists())

    def test_commit_reevaluates_latest_feedback_and_rolls_back_prior_rows(self):
        first = self._payroll(*self._person("TAX01"))
        second = self._payroll(*self._person("TAX02"))
        inputs = self._input(self._row(first, "first"), self._row(second, "second"))
        token = preflight_payroll_tax_import(**inputs)["preview_token"]

        def save(row, payload, replayed):
            if row.payroll_record_id == second.pk:
                raise ValidationError("提交时发现并发来源冲突。")
            return _save_feedback(row, payload, replayed)

        with patch("apps.hr.services.payroll_tax_import._save_feedback", side_effect=save):
            failed = commit_payroll_tax_import(**inputs, preview_token=token)
        self.assertFalse(failed["committed"])
        self.assertEqual(failed["rows"][1]["messages"], ["提交时发现并发来源冲突。"])
        self.assertTrue(all("tax_input_id" not in row for row in failed["rows"]))
        self.assertFalse(TaxInput.objects.exists())
        competing = record_tax_feedback(payroll_id=second.pk, gross_fingerprint=second.gross_fingerprint, tax_amount="1.00",
                                        source=FeedbackSource("FINANCE", "manual-tax", "1"))
        outdated = commit_payroll_tax_import(**inputs, preview_token=token)
        self.assertFalse(outdated["committed"])
        self.assertIn("引用当前版本", outdated["rows"][1]["messages"][0])
        self.assertEqual(list(TaxInput.objects.values_list("pk", flat=True)), [competing.pk])

    def test_delayed_correction_keeps_frozen_net_and_does_not_follow_new_batch(self):
        job, attendance = self._person("TAX01")
        original = self._payroll(job, attendance)
        first = self._input(self._row(original, "origin", amount="2.00"))
        token = preflight_payroll_tax_import(**first)["preview_token"]
        first_tax = TaxInput.objects.get(pk=commit_payroll_tax_import(**first, preview_token=token)["rows"][0]["tax_input_id"])
        social = confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, source_system_code="FINANCE", source_record_key="tax-social",
            source_version_key="1", personal_amount="10.00", employer_amount="0",
        ).pk)
        confirmed = confirm_payroll_net(original.pk, social_input_id=social.pk, tax_input_id=first_tax.pk)
        frozen_net = bytes(confirmed.net_ciphertext)
        revised_batch = self._batch(self.batch.batch_code, previous=self.batch)
        revised = self._payroll(job, attendance, batch=revised_batch)
        v2 = self._input(self._row(original, "origin", amount="0.00", previous=first_tax, reason="迟到反馈更正"), version="v2")
        self.assertFalse(preflight_payroll_tax_import(**{**v2, "batch_id": revised_batch.pk})["ok"])
        preview = preflight_payroll_tax_import(**v2)
        self.assertTrue(preview["ok"])
        committed = commit_payroll_tax_import(**v2, preview_token=preview["preview_token"])
        corrected = TaxInput.objects.get(pk=committed["rows"][0]["tax_input_id"])
        self.assertEqual((corrected.payroll_record_id, corrected.supersedes_id, _open(corrected)["tax_amount"]), (original.pk, first_tax.pk, "0.00"))
        self.assertFalse(TaxInput.objects.filter(payroll_record=revised).exists())
        confirmed.refresh_from_db()
        self.assertEqual((confirmed.adopted_tax_id, bytes(confirmed.net_ciphertext)), (first_tax.pk, frozen_net))
        self.assertEqual(_open(confirmed, net=True)["tax_amount"], "2.00")
        self.assertEqual(commit_payroll_tax_import(**first, preview_token=token)["rows"][0]["tax_input_id"], first_tax.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_template_preflight_and_commit_stay_in_isolated_preview(self):
        payroll = self._payroll(*self._person("TAX01"))
        inputs = self._input(self._row(payroll, "confirmed"))
        base = "/api/preview/payroll/tax-import/"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            template = self.client.get(base + "template/")
            self.assertEqual(template.status_code, 200)
            self.assertEqual(template.content.decode(), "\ufeff" + ",".join(TAX_IMPORT_COLUMNS) + "\r\n")
            self.assertIn("mboss-payroll-tax-v1.csv", template["Content-Disposition"])
            self.assertIn("no-store", template["Cache-Control"])
            result = self.client.post(base + "preflight/", inputs, content_type="application/json")
            self.assertEqual(result.status_code, 200)
            self.assertIn("no-store", result["Cache-Control"])
            self.assertFalse(TaxInput.objects.exists())
            token = result.json()["preview_token"]
            result = self.client.post(base + "commit/", {**inputs, "preview_token": token}, content_type="application/json")
            self.assertTrue(result.json()["committed"])
            self.assertEqual(result.json()["rows"][0]["tax_input_id"], TaxInput.objects.get().pk)
            self.assertEqual(self.client.get(base + "template/", REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            self.assertEqual(self.client.post(base + "preflight/", inputs, content_type="application/json").status_code, 404)
