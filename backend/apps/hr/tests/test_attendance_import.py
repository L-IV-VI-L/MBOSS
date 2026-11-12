"""标准模板和外部列映射出勤导入的预检、事务及来源重试。"""

from base64 import b64encode
import json
import re
from datetime import date
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import Workbook

from apps.hr.models import AttendanceMonth, Employee, Employment, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.attendance_import import (
    ATTENDANCE_IMPORT_COLUMNS, commit_attendance_import, inspect_attendance_import_columns, preflight_attendance_import,
)


class AttendanceImportTests(TestCase):
    """按明确任用匹配，保留来源身份及不完整值。"""

    month = date(2026, 11, 1)

    @classmethod
    def setUpTestData(cls):
        employee = Employee.objects.create(full_name="同一员工样例")
        other = Employee.objects.create(full_name="其他样例")
        cls.first = cls._employment(employee, 1, "OLD.001", date(2026, 10, 1), date(2026, 11, 10))
        cls.second = cls._employment(employee, 2, "NEW.001", date(2026, 11, 14))
        cls.outside = cls._employment(other, 1, "FUTURE.001", date(2026, 12, 1))

    @classmethod
    def _employment(cls, employee, episode, number, start, end=None):
        return Employment.objects.create(
            employee=employee, episode_no=episode, employee_no=number, hired_on=start, left_on=end,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def _inputs(self, *rows):
        return {
            "period_month": self.month, "source_record_key": "sample-attendance", "source_version_key": "v1",
            "source_reference": "合成台账", "csv_text": "\ufeff" + ",".join(ATTENDANCE_IMPORT_COLUMNS) + "\r\n"
            + "\r\n".join(",".join(row) for row in rows) + "\r\n",
        }

    def _row(self, job, line, unit="DAY", required="6.5", credited="0", rest=""):
        return job.employee_no, self.month.isoformat(), line, unit, required, credited, rest

    def test_preflight_only_reads_and_commit_preserves_exact_source_and_null_zero(self):
        inputs = self._inputs(self._row(self.first, "old-row"), self._row(self.second, "new-row", "", "", ""))
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_attendance_import(**inputs)
        self.assertTrue(preview["ok"])
        self.assertFalse(preview["committed"])
        self.assertTrue(all("mapped_values" not in row for row in preview["rows"]))
        legacy_source = {
            "source_system_code": "IMPORT", "source_record_key": inputs["source_record_key"],
            "source_version_key": inputs["source_version_key"], "source_line_key": "ROOT",
            "source_reference": inputs["source_reference"], "source_file_id": None,
        }
        legacy_snapshot = ["mboss-attendance-csv-v1", self.month.isoformat(), legacy_source, inputs["csv_text"]]
        legacy_token = sha256(json.dumps(legacy_snapshot, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
        self.assertEqual(preview["preview_token"], legacy_token)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(AttendanceMonth.objects.exists())

        committed = commit_attendance_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(committed["committed"])
        self.assertTrue(all("mapped_values" not in row for row in committed["rows"]))
        self.assertEqual([row["status_code"] for row in committed["rows"]], [RecordStatus.DRAFT, RecordStatus.INCOMPLETE])
        old = AttendanceMonth.objects.get(employment=self.first)
        new = AttendanceMonth.objects.get(employment=self.second)
        self.assertEqual(old.credited_units, 0)
        self.assertIsNone(old.rest_units)
        self.assertEqual(new.unit_code, "UNRESOLVED")
        self.assertIsNone(new.required_units)
        self.assertEqual(old.source_system_code, "IMPORT")
        self.assertEqual(old.source_record_key, inputs["source_record_key"])
        self.assertEqual(new.source_line_key, "new-row")
        self.assertEqual(new.source_reference, "合成台账")
        self.assertEqual((old.revision_no, new.revision_no), (1, 2))
        confirm_attendance_month(old.pk)
        replay = commit_attendance_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(replay["committed"])
        self.assertEqual([row["status"] for row in replay["rows"]], ["REUSE", "REUSE"])
        self.assertEqual(AttendanceMonth.objects.count(), 2)
        self.assertEqual(replay["rows"][0]["status_code"], RecordStatus.CONFIRMED)

    def test_preflight_reports_rows_outside_period_unknown_units_and_duplicate_sources(self):
        inputs = self._inputs(
            self._row(self.first, "duplicate"),
            self._row(self.second, "DUPLICATE"),
            self._row(self.outside, "future"),
            self._row(self.first, "bad-unit", "AUTO"),
            ("UNKNOWN", "2026-10-01", "other-period", "DAY", "1", "0", ""),
            ("MISSING", self.month.isoformat(), "missing-job", "DAY", "1", "1", ""),
        )
        report = preflight_attendance_import(**inputs)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["preview_token"])
        self.assertEqual([row["line"] for row in report["rows"]], [2, 3, 4, 5, 6, 7])
        self.assertTrue(all(row["status"] == "ERROR" for row in report["rows"]))
        self.assertFalse(AttendanceMonth.objects.exists())

    def test_changed_payload_or_competing_version_requires_fresh_preflight(self):
        inputs = self._inputs(self._row(self.first, "first"), self._row(self.second, "second"))
        preview = preflight_attendance_import(**inputs)
        modified = {**inputs, "source_reference": "变化的来源"}
        self.assertIn("重新预检", commit_attendance_import(**modified, preview_token=preview["preview_token"])["file_error"])
        self.assertFalse(AttendanceMonth.objects.exists())

        competing = record_attendance_month(
            employee_id=self.second.employee_id, employment_id=self.second.id, period_month=self.month,
            source=AttendanceSource("MANUAL", "competing", "1"), unit_code="DAY", required_units=10, credited_units=8,
        )
        invalid = commit_attendance_import(**inputs, preview_token=preview["preview_token"])
        self.assertFalse(invalid["committed"])
        self.assertEqual(invalid["rows"][1]["status"], "ERROR")
        self.assertEqual(list(AttendanceMonth.objects.values_list("id", flat=True)), [competing.id])

    def test_submit_validation_conflict_rolls_back_prior_rows(self):
        inputs = self._inputs(self._row(self.first, "first"), self._row(self.second, "second"))
        token = preflight_attendance_import(**inputs)["preview_token"]

        def save(**params):
            if params["employment_id"] == self.second.id:
                raise ValidationError("提交期间发生来源冲突。")
            return record_attendance_month(**params)

        with patch("apps.hr.services.attendance_import.record_attendance_month", side_effect=save):
            outcome = commit_attendance_import(**inputs, preview_token=token)
        self.assertFalse(outcome["committed"])
        self.assertEqual(outcome["rows"][1]["messages"], ["提交期间发生来源冲突。"])
        self.assertNotIn("record_id", outcome["rows"][0])
        self.assertFalse(AttendanceMonth.objects.exists())

    def test_malformed_or_over_precision_values_do_not_create_draft(self):
        inputs = self._inputs(self._row(self.first, "line", required="1.2345"))
        outcome = preflight_attendance_import(**inputs)
        self.assertEqual(outcome["rows"][0]["status"], "ERROR")
        bad_columns = preflight_attendance_import(**{**inputs, "csv_text": "employee_no,credited_units\nOLD.001,1"})
        self.assertIn("列名", bad_columns["file_error"])
        self.assertFalse(AttendanceMonth.objects.exists())

    def _mapped_inputs(self, csv_text, **mapping):
        return {**self._inputs(), "csv_text": csv_text, "column_mapping": {
            "employee_no": {"column": 2}, "source_line_key": {"column": 3}, **mapping,
        }}

    def test_external_mapping_preserves_physical_rows_zero_and_source_replay(self):
        inputs = self._mapped_inputs(
            '\ufeff计薪,任用工号,来源行,应出勤,未映射说明\r\n'
            ' 0 , OLD.001 ,old-source,6.5,"只在源文件\n跨行备注"\r\n\r\n'
            ',NEW.001,new-source,,未映射文本\r\n',
            unit_code={"value": "DAY"}, credited_units={"column": 1}, required_units={"column": 4},
        )
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_attendance_import(**inputs)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(AttendanceMonth.objects.exists())
        self.assertTrue(preview["ok"])
        self.assertEqual([row["line"] for row in preview["rows"]], [2, 5])
        preview_values = [
            {"unit_code": "DAY", "required_units": "6.5", "credited_units": "0", "rest_units": None},
            {"unit_code": "DAY", "required_units": None, "credited_units": None, "rest_units": None},
        ]
        self.assertEqual([row["mapped_values"] for row in preview["rows"]], preview_values)
        changed = {**inputs, "column_mapping": {**inputs["column_mapping"], "credited_units": {"column": 4}}}
        rejected = commit_attendance_import(**changed, preview_token=preview["preview_token"])
        self.assertIn("重新预检", rejected["file_error"])
        self.assertFalse(AttendanceMonth.objects.exists())
        committed = commit_attendance_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(committed["committed"])
        self.assertEqual([row["status_code"] for row in committed["rows"]], [RecordStatus.DRAFT, RecordStatus.INCOMPLETE])
        self.assertEqual([row["mapped_values"] for row in committed["rows"]], preview_values)
        old = AttendanceMonth.objects.get(employment=self.first)
        self.assertEqual((old.period_month, old.unit_code, old.credited_units, old.source_line_key), (self.month, "DAY", 0, "old-source"))
        self.assertIsNone(AttendanceMonth.objects.get(employment=self.second).required_units)
        self.assertNotIn("跨行备注", repr(list(AttendanceMonth.objects.values())))
        self.assertNotIn("未映射文本", repr(committed))
        confirm_attendance_month(old.pk)
        replay = commit_attendance_import(**inputs, preview_token=preview["preview_token"])
        self.assertEqual([row["status"] for row in replay["rows"]], ["REUSE", "REUSE"])
        self.assertEqual([row["mapped_values"] for row in replay["rows"]], preview_values)
        self.assertEqual(replay["rows"][0]["status_code"], RecordStatus.CONFIRMED)
        self.assertEqual(AttendanceMonth.objects.count(), 2)

    def test_mapped_preflight_marks_bad_width_and_wrong_mapped_month_by_physical_line(self):
        inputs = self._mapped_inputs(
            "月份,工号,来源行,单位,计薪量\n2026-11-01,OLD.001,old,DAY,1\n2026-11-01,NEW.001,short,DAY\n\n"
            "2026-10-01,NEW.001,wrong-month,DAY,1\n",
            period_month={"column": 1}, unit_code={"column": 4}, credited_units={"column": 5},
        )
        report = preflight_attendance_import(**inputs)
        self.assertFalse(report["ok"])
        self.assertIsNone(report["preview_token"])
        self.assertEqual([row["line"] for row in report["rows"]], [2, 3, 5])
        self.assertEqual(report["rows"][0]["status_code"], RecordStatus.INCOMPLETE)
        self.assertEqual(report["rows"][0]["mapped_values"]["credited_units"], "1")
        self.assertTrue(all("mapped_values" not in row for row in report["rows"][1:]))
        self.assertIn("列数", report["rows"][1]["messages"][0])
        self.assertIn("与本次导入月份一致", report["rows"][2]["messages"][0])
        self.assertFalse(AttendanceMonth.objects.exists())

    def test_mapping_requires_column_for_identity_and_quantity_and_matching_fixed_period(self):
        csv_text = "数量,工号,来源行\n10,OLD.001,test\n"
        self.assertEqual(inspect_attendance_import_columns(csv_text), [
            {"index": 1, "label": "数量"}, {"index": 2, "label": "工号"}, {"index": 3, "label": "来源行"},
        ])
        for key, entry, message in (
            ("employee_no", {"value": "OLD.001"}, "employee_no"),
            ("source_line_key", {"value": "test"}, "source_line_key"),
            ("credited_units", {"value": "10"}, "credited_units"),
            ("period_month", {"value": "2026-10-01"}, "固定归属月"),
            ("credited_units", {"column": 4}, "credited_units"),
        ):
            with self.subTest(field=key, mapping=entry):
                report = preflight_attendance_import(**self._mapped_inputs(csv_text, **{key: entry}))
                self.assertIn(message, report["file_error"])
                self.assertIsNone(report["preview_token"])
        inputs = self._mapped_inputs(csv_text, credited_units={"column": 1}, period_month={"value": self.month.isoformat()})
        del inputs["column_mapping"]["source_line_key"]
        self.assertIn("必填", preflight_attendance_import(**inputs)["file_error"])
        self.assertFalse(AttendanceMonth.objects.exists())

    @override_settings(ROOT_URLCONF="apps.pm.tests.attendance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_columns_and_mapped_commit_use_existing_isolated_endpoints(self):
        csv_text = "工号,工号,稳定行,计薪量\n不采用,OLD.001,actual-row,1\n"
        inputs = self._mapped_inputs(csv_text, credited_units={"column": 4}, unit_code={"value": "DAY"})
        inputs["period_month"] = self.month.isoformat()
        base = "/api/preview/attendance/import/"
        configured_name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured_name))):
            response = self.client.post(base + "columns/", {"csv_text": csv_text}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.json()["columns"][:2], [{"index": 1, "label": "工号"}, {"index": 2, "label": "工号"}])
            self.assertNotIn("不采用", response.content.decode())
            rejected = self.client.post(base + "columns/", {"csv_text": csv_text}, content_type="application/json", REMOTE_ADDR="192.0.2.12")
            self.assertEqual(rejected.status_code, 404)
            preview = self.client.post(base + "preflight/", inputs, content_type="application/json").json()
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["rows"][0]["mapped_values"], {
                "unit_code": "DAY", "required_units": None, "credited_units": "1", "rest_units": None,
            })
            self.assertFalse(AttendanceMonth.objects.exists())
            response = self.client.post(base + "commit/", {**inputs, "preview_token": preview["preview_token"]}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["committed"])
        self.assertEqual(AttendanceMonth.objects.get().source_line_key, "actual-row")

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_workbook_endpoints_use_explicit_header_and_revalidate_before_saving(self):
        book = Workbook()
        book.active.title = "出勤"
        book.create_sheet("说明").append(["无关说明"])
        book["出勤"].append(["月度台账"])
        book["出勤"].append(["工号", "行标识", "应出勤", "计薪出勤"])
        book["出勤"].append([self.first.employee_no, "0001", 3, 0])
        book["出勤"].append([])
        book["出勤"].append([self.second.employee_no, "0002", 4, 4])
        with BytesIO() as stream:
            book.save(stream)
            file = {"data": b64encode(stream.getvalue()).decode("ascii"), "sheet": "出勤", "header_row": 2}
        book.close()
        mapping = {"employee_no": {"column": 1}, "source_line_key": {"column": 2},
                   "required_units": {"column": 3}, "credited_units": {"column": 4}, "unit_code": {"value": "DAY"}}
        inputs = {"period_month": self.month.isoformat(), "source_record_key": "xlsx-attendance", "source_version_key": "1",
                  "workbook": file, "column_mapping": mapping}
        configured_name = settings.DATABASES["default"]["NAME"]
        base = "/api/preview/attendance/import/workbook/"
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured_name))):
            response = self.client.post("/api/preview/workbook-import/sheets/", {"data": file["data"]}, content_type="application/json")
            self.assertEqual(response.json()["sheets"], [{"name": "出勤"}, {"name": "说明"}])
            self.assertIn("no-store", response["Cache-Control"])
            response = self.client.post("/api/preview/workbook-import/columns/", file, content_type="application/json")
            self.assertEqual(response.json()["columns"][3], {"index": 4, "label": "计薪出勤"})
            preview = self.client.post(base + "preflight/", inputs, content_type="application/json").json()
            self.assertTrue(preview["ok"])
            self.assertEqual([row["line"] for row in preview["rows"]], [3, 5])
            self.assertEqual(preview["rows"][0]["mapped_values"]["credited_units"], "0")
            attempt = {**inputs, "preview_token": preview["preview_token"]}
            changed = attempt | {"column_mapping": {**mapping, "credited_units": {"column": 3}}}
            self.assertFalse(self.client.post(base + "commit/", changed, content_type="application/json").json()["committed"])
            self.assertFalse(AttendanceMonth.objects.exists())
            self.assertTrue(self.client.post(base + "commit/", attempt, content_type="application/json").json()["committed"])
        self.assertEqual(list(AttendanceMonth.objects.order_by("revision_no").values_list("source_line_key", "credited_units")),
                         [("0001", 0), ("0002", 4)])
