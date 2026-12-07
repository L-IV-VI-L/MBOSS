"""校验两种业务原表的列归属、月份、员工身份及图片锚点。"""
from datetime import date
from unittest import TestCase

from django.core.exceptions import ValidationError

from apps.hr.services.attendance_file_preview import preview_workbook
from .attendance_file_samples import source_examples, workbook


class AttendanceFileParserTests(TestCase):
    def test_daily_source_and_salary_pictures_are_bound_to_their_row(self):
        report = preview_workbook(source_examples()[0])
        self.assertEqual((report["format_name"], report["period"], report["day_fields"]),
                         ("逐日考勤汇总", "2026-11", ["每日考勤结果"]))
        first, second = report["rows"]
        self.assertEqual(first["days"], [["√"], ["正常(09:02),缺卡(-)"]])
        self.assertEqual((first["metrics"]["实际出勤天数"], first["metrics"]["剩余休假天数"]), ("20.5", "0"))
        self.assertEqual(first["note_images"], [{"cell": "K2", "image": "1"}])
        self.assertTrue(report["images"]["1"].startswith("data:image/png;base64,"))
        self.assertEqual((second["identity_issue"], second["days"], second["note_images"]), ("缺少工号", [["-"], [""]], []))
        self.assertEqual((second["metrics"]["确认状态"], second["metrics"]["实际出勤天数"]), ("", "0"))

    def test_grouped_workbook_ignores_inaccurate_a1_dimension(self):
        report = preview_workbook(source_examples()[1])
        self.assertEqual(report["day_fields"], ["打卡时间", "每日考勤结果"])
        self.assertEqual(report["rows"][0]["days"], [["09:00,18:00", "正常"]])
        self.assertEqual(report["rows"][0]["metrics"]["工作日出勤天数"], "19.5")

    def test_simple_sheets_require_selection_and_preserve_identifiers(self):
        flat = [["月份", "姓名", "工号", "应出勤天数", "实际出勤天数"],
                [date(2026, 11, 1), "甲", "001", 20, 0], ["2026-11", "乙", "001", 20, 19]]
        file = workbook(flat, flat)
        self.assertEqual(preview_workbook(file), {"sheets": ["出勤1", "出勤2"]})
        chosen = preview_workbook(file, "出勤2")
        self.assertEqual(chosen["dates"], [])
        self.assertEqual([(r["number"], r["identity_issue"]) for r in chosen["rows"]], [("001", "工号重复")] * 2)

    def test_invalid_dates_formulas_and_inconsistent_months(self):
        header = ["姓名", "工号", "应出勤天数", "实际出勤天数"]
        for extra, values in [
            (["2026-11-01", "2026-11-01"], ["√", "-"]),
            (["2026-11-01", "2026-12-01"], ["√", "-"]),
            (["2026-11-31"], ["√"]), (["2026-11-01"], ["=1+1"]),
            (["2026-11-01", "月份"], ["√", "2026-12"]),
        ]:
            with self.subTest(columns=extra, values=values), self.assertRaises(ValidationError):
                preview_workbook(workbook([header + extra, ["合成", "AB", 1, 1] + values]))
