"""社保账单合计 CSV 的版本、事务与隔离入口。"""

import csv
import re
from base64 import b64encode
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.hr.models import Employee, RecordStatus, SocialInput
from apps.hr.services.payroll_inputs import confirm_social_input, get_confirmed_social_input, get_social_input_amounts, record_social_input
from apps.hr.services.payroll_social_import import (
    MAX_CSV_BYTES, SOCIAL_IMPORT_COLUMNS, _save_prepared_social_input, commit_social_import, preflight_social_import,
)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="social-import-test", MBOSS_PAYROLL_KEYS={"social-import-test": b64encode(b"s" * 32).decode()})
class PayrollSocialImportTests(TestCase):
    month = date(2026, 11, 1)

    def setUp(self):
        self.first = Employee.objects.create(full_name="社保导入样例一")
        self.second = Employee.objects.create(full_name="社保导入样例二")

    def _file(self, *rows):
        output = StringIO(newline="")
        output.write("\ufeff")
        writer = csv.writer(output)
        writer.writerow(SOCIAL_IMPORT_COLUMNS)
        writer.writerows(rows)
        return output.getvalue()

    def _row(self, employee, line, *, personal="0", employer="", previous=None, reason=""):
        return (employee.pk, line, personal, employer, previous.pk if previous else "", reason)

    def _input(self, *rows, version="v1", month=None):
        return {"period_month": month or self.month, "source_record_key": "social-statement-demo",
                "source_version_key": version, "source_reference": "社保缴费账单核对样例", "csv_text": self._file(*rows)}

    def _submit(self, inputs):
        preview = preflight_social_import(**inputs)
        self.assertTrue(preview["ok"], preview)
        result = commit_social_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"], result)
        return result

    def _manual(self, employee, *, month=None):
        return record_social_input(employee_id=employee.pk, period_month=month or self.month, personal_amount="5.00",
                                   source_system_code="MANUAL", source_record_key=f"manual-{employee.pk}",
                                   source_version_key="1", source_reference="账单原件")

    def test_read_only_preflight_preserves_zero_missing_and_encrypted_manual_confirmation(self):
        inputs = self._input(self._row(self.first, "first"), (), self._row(self.second, "second", personal=""))
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_social_import(**inputs)
        self.assertTrue(preview["ok"])
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(SocialInput.objects.exists())
        self.assertEqual(
            [(row["line"], row["status"], row["status_code"], row["personal_amount"], row["employer_amount"]) for row in preview["rows"]],
            [(2, "READY", "DRAFT", "0.00", None), (4, "READY", "INCOMPLETE", None, None)],
        )

        result = commit_social_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"])
        first, second = [SocialInput.objects.get(pk=row["social_input_id"]) for row in result["rows"]]
        self.assertEqual((first.employee_id, first.period_month, first.detail_level_code), (self.first.pk, self.month, "TOTAL_ONLY"))
        self.assertEqual((first.source_system_code, first.source_record_key, first.source_version_key, first.source_line_key,
                          first.source_reference, first.source_file_id), ("IMPORT", "social-statement-demo", "v1", "first", inputs["source_reference"], None))
        first_amounts = get_social_input_amounts(first)
        self.assertEqual((first_amounts.personal_amount, first_amounts.employer_amount), (Decimal("0.00"), None))
        self.assertEqual(get_social_input_amounts(second).personal_amount, None)
        self.assertNotIn(b'"personal_amount"', bytes(first.amounts_ciphertext))
        self.assertFalse(first.items.exists() or second.items.exists())
        self.assertIsNone(get_confirmed_social_input(employee_id=self.first.pk, period_month=self.month))
        self.assertEqual(confirm_social_input(first.pk).status_code, RecordStatus.CONFIRMED)
        with self.assertRaises(ValidationError):
            confirm_social_input(second.pk)

        replay = commit_social_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(replay["committed"])
        self.assertEqual([(row["status"], row["status_code"], row["social_input_id"]) for row in replay["rows"]],
                         [("REUSE", "CONFIRMED", first.pk), ("REUSE", "INCOMPLETE", second.pk)])
        self.assertEqual(SocialInput.objects.count(), 2)

    def test_strict_rows_stable_identifiers_and_amounts(self):
        cases = [
            ((self._row(self.first, "a"), self._row(self.first, "b")), "只能出现一次"),
            ((self._row(self.first, "ROW"), self._row(self.second, "row")), "来源行标识须唯一"),
            (((2**63, "overflow", "", "", "", ""),), "稳定员工"),
            (((max(self.first.pk, self.second.pk) + 1, "missing", "", "", "", ""),), "不存在"),
            (((self.first.pk, "short", ""),), "列数"),
            ((self._row(self.first, "negative", personal="-1"),), "非负"),
            ((self._row(self.first, "exponent", employer="1e2"),), "两位小数"),
            ((self._row(self.first, "precision", employer="1.001"),), "两位小数"),
            ((self._row(self.first, "missing-prior", reason="更正说明"),), "同时填写"),
        ]
        for rows, message in cases:
            with self.subTest(rows=rows):
                report = preflight_social_import(**self._input(*rows))
                self.assertFalse(report["ok"])
                self.assertIsNone(report["preview_token"])
                self.assertTrue(all(message in row["messages"][0] for row in report["rows"]), report)
        inputs = self._input(self._row(self.first, "a"))
        for invalid in (
            {**inputs, "period_month": self.month.replace(day=2)},
            {**inputs, "source_reference": ""},
            {**inputs, "source_reference": "账单" + chr(0xD800)},
            {**inputs, "source_record_key": "bad\x00source"},
            {**inputs, "csv_text": inputs["csv_text"].replace("employee_id", "employee_no", 1)},
            {**inputs, "csv_text": "x" * (MAX_CSV_BYTES + 1)},
            self._input(*[self._row(self.first, str(index)) for index in range(201)]),
        ):
            with self.subTest(period=invalid["period_month"], csv_length=len(invalid["csv_text"])):
                self.assertTrue(preflight_social_import(**invalid)["file_error"])
        self.assertFalse(SocialInput.objects.exists())

    def test_correction_requires_latest_same_employee_and_month_and_keeps_confirmed_history(self):
        first = self._input(self._row(self.first, "a", personal="3.50", employer="12"))
        original = confirm_social_input(self._submit(first)["rows"][0]["social_input_id"])
        changed = self._input(self._row(self.first, "a", personal="4.25"))
        self.assertFalse(preflight_social_import(**changed)["ok"])
        self.assertFalse(preflight_social_import(**{**changed, "source_version_key": "v2"})["ok"])
        unrelated = self._manual(self.second)
        wrong_month = self._manual(self.first, month=self.month.replace(month=10))
        for wrong_prior in unrelated, wrong_month:
            mismatch = self._input(self._row(self.first, "a", previous=wrong_prior, reason="更正"), version="v2")
            self.assertFalse(preflight_social_import(**mismatch)["ok"])
        v2 = self._input(self._row(self.first, "a", employer="0", previous=original, reason="账单更正"), version="v2")
        corrected = SocialInput.objects.get(pk=self._submit(v2)["rows"][0]["social_input_id"])
        self.assertEqual((corrected.supersedes_id, corrected.revision_no, corrected.change_reason, corrected.status_code),
                         (original.pk, 2, "账单更正", RecordStatus.DRAFT))
        self.assertEqual(get_confirmed_social_input(employee_id=self.first.pk, period_month=self.month).pk, original.pk)
        v3_stale = self._input(self._row(self.first, "a", previous=original, reason="引用了过时的原版"), version="v3")
        self.assertFalse(preflight_social_import(**v3_stale)["ok"])
        self.assertEqual(confirm_social_input(corrected.pk).status_code, RecordStatus.CONFIRMED)
        self.assertEqual(get_confirmed_social_input(employee_id=self.first.pk, period_month=self.month).pk, corrected.pk)
        self.assertEqual(get_social_input_amounts(original).personal_amount, Decimal("3.50"))
        self.assertEqual(self._submit(first)["rows"][0]["social_input_id"], original.pk)
        self.assertEqual(self._submit(v2)["rows"][0]["social_input_id"], corrected.pk)

    def test_commit_revalidates_preflight_and_rolls_back_all_rows(self):
        inputs = self._input(self._row(self.first, "a"), self._row(self.second, "b"))
        token = preflight_social_import(**inputs)["preview_token"]
        for changed in (
            {"period_month": self.month.replace(month=12)}, {"source_record_key": "other"},
            {"source_version_key": "v2"}, {"source_reference": "不同账单证据"}, {"csv_text": inputs["csv_text"].replace(",b,", ",c,")},
        ):
            self.assertIn("重新预检", commit_social_import(**{**inputs, **changed}, preview_token=token)["file_error"])

        def save(record, *, actor_id):
            if record.values["employee_id"] == self.second.pk:
                raise ValidationError("提交时发现并发来源冲突。")
            return _save_prepared_social_input(record, actor_id=actor_id)

        with patch("apps.hr.services.payroll_social_import._save_prepared_social_input", side_effect=save):
            rolled_back = commit_social_import(**inputs, preview_token=token)
        self.assertFalse(rolled_back["committed"])
        self.assertEqual(rolled_back["rows"][1]["messages"], ["提交时发现并发来源冲突。"])
        self.assertTrue(all("social_input_id" not in row for row in rolled_back["rows"]))
        self.assertFalse(SocialInput.objects.exists())

        competing = self._manual(self.second)
        stale = commit_social_import(**inputs, preview_token=token)
        self.assertFalse(stale["committed"])
        self.assertEqual(stale["rows"][1]["status"], "ERROR")
        self.assertEqual(list(SocialInput.objects.values_list("pk", flat=True)), [competing.pk])

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_inputs_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_isolated_http_template_preflight_submit_and_separate_confirm(self):
        path = "/api/preview/payroll-inputs/social-import/"
        inputs = {**self._input(self._row(self.first, "a")), "period_month": self.month.isoformat()}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            template = self.client.get(path + "template/")
            self.assertEqual(template.status_code, 200)
            self.assertEqual(template.content.decode(), "\ufeff" + ",".join(SOCIAL_IMPORT_COLUMNS) + "\r\n")
            self.assertIn("mboss-social-totals-v1.csv", template["Content-Disposition"])
            self.assertIn("no-store", template["Cache-Control"])
            preview = self.client.post(path + "preflight/", inputs, content_type="application/json")
            self.assertEqual(preview.status_code, 200)
            self.assertIn("no-store", preview["Cache-Control"])
            self.assertFalse(SocialInput.objects.exists())
            self.assertEqual(self.client.post(path + "commit/", inputs, content_type="application/json").status_code, 400)
            payload = {**inputs, "preview_token": preview.json()["preview_token"]}
            committed = self.client.post(path + "commit/", payload, content_type="application/json")
            self.assertTrue(committed.json()["committed"])
            self.assertIn("no-store", committed["Cache-Control"])
            record = SocialInput.objects.get()
            self.assertEqual((committed.json()["rows"][0]["social_input_id"], record.status_code), (record.pk, "DRAFT"))
            confirmed = self.client.post(f"/api/preview/social-inputs/{record.pk}/confirm/",
                                         {"employee_id": self.first.pk}, content_type="application/json")
            self.assertEqual(confirmed.json()["status_code"], "CONFIRMED")
            self.assertEqual(self.client.get(path + "template/", REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_non_isolated"):
            self.assertEqual(self.client.post(path + "commit/", payload, content_type="application/json").status_code, 404)
