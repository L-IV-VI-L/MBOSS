"""工资标准 XLSX 的有效区间、来源重放及隔离提交。"""

import re
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from openpyxl import Workbook, load_workbook

from apps.hr.models import Assignment, Employment, RecordStatus, WageStandard, WageStandardItem
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll_inputs import (
    confirm_wage_standard, get_wage_standard_item_amount, get_wage_standard_segments, record_wage_standard,
)
from apps.hr.services.payroll_wage_import import (
    MAX_ROWS, WAGE_IMPORT_COLUMNS, WAGE_IMPORT_SHEET, _save_prepared_wage_standard, commit_wage_import, preflight_wage_import,
)


def _encode_workbook(workbook):
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return b64encode(output.getvalue()).decode()


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="wage-import-test", MBOSS_PAYROLL_KEYS={"wage-import-test": b64encode(b"w" * 32).decode()})
class PayrollWageImportTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        self.assignment = AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR)
        self.first = hire_employee(full_name="工资导入员工一", hired_on=self.month, employee_no="000042", assignment=self.assignment)
        self.second = hire_employee(full_name="工资导入员工二", hired_on=self.month, employee_no="000043", assignment=self.assignment)

    def _row(self, group, **overrides):
        values = dict(zip(WAGE_IMPORT_COLUMNS, (
            group, self.first.employee_no, self.month, None, "BASE", "基本工资", "600.00", "PRORATE", None, None,
        ), strict=True))
        values.update(overrides)
        return [values[key] for key in WAGE_IMPORT_COLUMNS]

    def _input(self, *rows, source="工资台账-标准", version="v1", title=WAGE_IMPORT_SHEET, columns=WAGE_IMPORT_COLUMNS):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = title
        sheet.append(columns)
        for row in rows:
            sheet.append(row)
        return {
            "source_record_key": source, "source_version_key": version, "source_reference": "已核对的工资依据",
            "workbook_data": _encode_workbook(workbook),
        }

    def _submit(self, inputs):
        preview = preflight_wage_import(**inputs)
        self.assertTrue(preview["ok"], preview)
        result = commit_wage_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"], result)
        return result

    def _manual(self, job, *, valid_from=None, valid_to=None, confirmed=False):
        draft = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=valid_from or self.month, valid_to=valid_to,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "200.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"manual-{job.pk}", source_version_key="1",
        )
        return confirm_wage_standard(draft.pk) if confirmed else draft

    def test_draft_correction_and_confirmation_after_workbook_preview(self):
        prior = self._manual(self.first)
        values = {"supersedes_wage_standard_id": prior.pk, "correction_reason": "更正原始草稿"}
        early = self._row("early", valid_to=date(2026, 11, 15), **values)
        late = self._row("late", valid_from=date(2026, 11, 15), **values)
        self.assertFalse(preflight_wage_import(**self._input(early, late))["ok"])
        inputs = self._input(self._row("only", **values))
        saved = self._submit(inputs)
        new = WageStandard.objects.get(pk=saved["rows"][0]["wage_standard_id"])
        self.assertEqual(new.corrects_draft_id, prior.pk)
        self.assertEqual(self._submit(inputs)["rows"][0]["status"], "REUSE")
        values["supersedes_wage_standard_id"] = new.pk
        update = self._input(self._row("only", **values), version="v2")
        token = preflight_wage_import(**update)["preview_token"]
        self.assertTrue(token)
        confirm_wage_standard(new.pk)
        result = commit_wage_import(**update, preview_token=token)
        self.assertFalse(result["committed"])
        self.assertIn("重新预检", result["file_error"])
        self.assertEqual(WageStandard.objects.count(), 2)

    def test_read_only_preflight_grouped_encrypted_items_and_exact_replay_after_confirmation(self):
        base = self._row("00002", valid_to=date(2026, 11, 15), amount=450.5)
        zero = self._row("00002", valid_to="2026-11-15", item_code="LUNCH", item_name="餐费", amount="0", attendance_policy_code="NOT_PRORATE")
        later = self._row("next", valid_from="2026-11-15", valid_to=self.end, attendance_policy_code="UNRESOLVED")
        inputs = self._input(base, [], zero, later)
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_wage_import(**inputs)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(WageStandard.objects.exists())
        self.assertEqual([(row["line"], row["amount"], row["confirmation_order"]) for row in preview["rows"]],
                         [(2, "450.50", 1), (4, "0.00", 1), (5, "600.00", 2)])

        result = commit_wage_import(**inputs, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"], result)
        first_id, second_id, later_id = [row["wage_standard_id"] for row in result["rows"]]
        self.assertEqual(first_id, second_id)
        self.assertNotEqual(first_id, later_id)
        standard = WageStandard.objects.get(pk=first_id)
        self.assertEqual(
            (standard.employment_id, standard.source_record_key, standard.source_version_key, standard.source_line_key, standard.status_code),
            (self.first.pk, inputs["source_record_key"], "v1", "00002", RecordStatus.DRAFT),
        )
        self.assertEqual({item.item_code: get_wage_standard_item_amount(item) for item in standard.items.all()},
                         {"BASE": Decimal("450.50"), "LUNCH": Decimal("0.00")})
        self.assertTrue(all(b'"amount"' not in bytes(item.amount_ciphertext) for item in standard.items.all()))
        self.assertEqual(confirm_wage_standard(first_id).status_code, RecordStatus.CONFIRMED)
        self.assertEqual(confirm_wage_standard(later_id).status_code, RecordStatus.CONFIRMED)
        segments = get_wage_standard_segments(employee_id=self.first.employee_id, employment_id=self.first.pk,
                                              valid_from=self.month, valid_to=self.end)
        self.assertEqual([segment.standard.pk for segment in segments], [first_id, later_id])

        reordered = self._submit(self._input(zero, later, base))
        self.assertEqual([(row["status"], row["wage_standard_id"], row["status_code"]) for row in reordered["rows"]],
                         [("REUSE", first_id, "CONFIRMED"), ("REUSE", later_id, "CONFIRMED"), ("REUSE", first_id, "CONFIRMED")])
        self.assertFalse(preflight_wage_import(**self._input(base, later))["ok"])
        self.assertFalse(preflight_wage_import(**self._input(base, zero[:-4] + ["0.01", "NOT_PRORATE", None, None], later))["ok"])
        self.assertEqual(WageStandard.objects.count(), 2)

    def test_groups_validate_physical_rows_identifiers_and_explicit_amount_policy(self):
        inputs = self._input(
            self._row("duplicate"), self._row("DUPLICATE", item_code="base"),
            self._row("disagree"), self._row("disagree", valid_to=self.end, item_code="LUNCH"),
            self._row("bad-number", employee_no=42), self._row("unknown", employee_no="1234"),
            self._row("date", valid_from="2026/11/1"), self._row("bounds", valid_to=self.month),
            self._row("missing", amount=""), self._row("negative", amount="-0.01"),
            self._row("precise", amount="0.001"), self._row("formula", amount="=1+1"),
            self._row("unmarked", attendance_policy_code=""), self._row("unclear", supersedes_wage_standard_id=1),
        )
        result = preflight_wage_import(**inputs)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["preview_token"])
        expected = (
            "须唯一", "须唯一", "须一致", "须一致", "文本单元格", "已确认任用", "YYYY-MM-DD", "排他上限",
            "最多两位", "非负金额", "最多两位", "含公式", "明确的出勤折算方式", "同时填写",
        )
        for index, (row, message) in enumerate(zip(result["rows"], expected, strict=True), 2):
            self.assertEqual((row["line"], row["status"]), (index, "ERROR"))
            self.assertIn(message, row["messages"][0])
        for invalid in (
            self._input(self._row("wrong"), title="不是模板"),
            self._input(self._row("wrong"), columns=(*WAGE_IMPORT_COLUMNS, "extra")),
            self._input(*[self._row(str(number)) for number in range(MAX_ROWS + 1)]),
        ):
            self.assertTrue(preflight_wage_import(**invalid)["file_error"])
        self.assertFalse(WageStandard.objects.exists())

    def test_prior_must_be_confirmed_and_replacement_can_open_adjacent_period(self):
        original = self._manual(self.first, confirmed=True)
        other = self._manual(self.second)
        self.assertFalse(preflight_wage_import(**self._input(self._row("overlap"), version="v2"))["ok"])
        invalid_prior = self._input(self._row("bad-prior", supersedes_wage_standard_id=other.pk, correction_reason="调薪"))
        self.assertFalse(preflight_wage_import(**invalid_prior)["ok"])

        start = date(2026, 11, 10)
        middle = date(2026, 11, 20)
        replacement = self._row("corrected", valid_from=start, valid_to=middle, supersedes_wage_standard_id=original.pk, correction_reason="按调薪通知")
        following = self._row("later", valid_from=middle, valid_to=self.end)
        result = self._submit(self._input(following, replacement, version="v2"))
        self.assertEqual([row["confirmation_order"] for row in result["rows"]], [2, 1])
        following_id, replacement_id = [row["wage_standard_id"] for row in result["rows"]]
        with self.assertRaises(ValidationError):
            confirm_wage_standard(following_id)
        amended = confirm_wage_standard(replacement_id)
        self.assertEqual((amended.supersedes_id, amended.change_reason), (original.pk, "按调薪通知"))
        confirm_wage_standard(following_id)
        original.refresh_from_db()
        self.assertIsNone(original.valid_to)
        segments = get_wage_standard_segments(employee_id=self.first.employee_id, employment_id=self.first.pk,
                                              valid_from=self.month, valid_to=self.end)
        self.assertEqual([segment.standard.pk for segment in segments], [original.pk, replacement_id, following_id])

    def test_same_file_overlap_fails_and_alternative_drafts_stay_subject_to_confirmation(self):
        overlap = self._input(self._row("first"), self._row("other", valid_from=date(2026, 11, 6)))
        report = preflight_wage_import(**overlap)
        self.assertTrue(all("同一员工" in row["messages"][0] for row in report["rows"]))
        original_draft = self._manual(self.first)
        other_file = self._input(self._row("alternative"))
        alternative = self._submit(other_file)["rows"][0]["wage_standard_id"]
        self.assertNotEqual(original_draft.pk, alternative)
        confirm_wage_standard(original_draft.pk)
        with self.assertRaises(ValidationError):
            confirm_wage_standard(alternative)
        self.assertEqual(self._submit(other_file)["rows"][0]["status"], "REUSE")
        self.assertEqual(WageStandard.objects.get(pk=alternative).status_code, RecordStatus.DRAFT)

    def test_adjacent_replacements_of_one_predecessor_can_confirm_in_reported_order(self):
        original = self._manual(self.first, confirmed=True)
        later_start = date(2026, 11, 20)
        earlier = self._row("earlier", valid_from=date(2026, 11, 10), valid_to=later_start,
                            supersedes_wage_standard_id=original.pk, correction_reason="同一前版的早段")
        later = self._row("later", valid_from=later_start, valid_to=self.end,
                          supersedes_wage_standard_id=original.pk, correction_reason="同一前版的晚段")
        result = self._submit(self._input(earlier, later))
        self.assertEqual([row["confirmation_order"] for row in result["rows"]], [2, 1])
        for row in sorted(result["rows"], key=lambda row: row["confirmation_order"]):
            confirm_wage_standard(row["wage_standard_id"])
        segments = get_wage_standard_segments(employee_id=self.first.employee_id, employment_id=self.first.pk,
                                              valid_from=self.month, valid_to=self.end)
        self.assertEqual([segment.standard.pk for segment in segments],
                         [original.pk, *[row["wage_standard_id"] for row in result["rows"]]])

    def test_historical_appointment_requires_valid_interval_and_exact_old_number(self):
        end_old = date(2026, 11, 10)
        leave_employment(employment_id=self.first.pk, left_on=date(2026, 11, 9))
        current = rehire_employee(
            employee_id=self.first.employee_id, hired_on=end_old, employee_no="H042", assignment=self.assignment,
        )
        draft_job = Employment.objects.create(employee_id=self.second.employee_id, episode_no=2, employee_no="DRAFT42", hired_on=self.month)
        for bad, reason in (
            (self._row("draft", employee_no=draft_job.employee_no), "已确认任用"),
            (self._row("wrong-case", employee_no=current.employee_no.lower(), valid_from=end_old), "已确认任用"),
            (self._row("too-long", valid_to=self.end), "有效期间"),
            (self._row("too-late", valid_from=end_old), "有效期间"),
        ):
            result = preflight_wage_import(**self._input(bad))
            self.assertFalse(result["ok"])
            self.assertIn(reason, result["rows"][0]["messages"][0])
        historical = self._row("old-job", valid_to=end_old)
        new = self._row("new-job", employee_no=current.employee_no, valid_from=end_old)
        result = self._submit(self._input(historical, new))
        self.assertEqual([row["employment_id"] for row in result["rows"]], [self.first.pk, current.pk])
        self.assertEqual({row["employee_id"] for row in result["rows"]}, {self.first.employee_id})

    def test_commit_revalidates_confirmed_history_and_rolls_back_all_groups(self):
        inputs = self._input(self._row("one"), self._row("two", employee_no=self.second.employee_no))
        token = preflight_wage_import(**inputs)["preview_token"]
        for changed in ({"source_version_key": "v2"}, {"source_reference": "不同依据"}, {"workbook_data": self._input(self._row("three"))["workbook_data"]}):
            self.assertIn("重新预检", commit_wage_import(**{**inputs, **changed}, preview_token=token)["file_error"])

        def save(prepared, *, actor_id):
            if prepared.values["employee_id"] == self.second.employee_id:
                raise ValidationError("并发来源冲突。")
            return _save_prepared_wage_standard(prepared, actor_id=actor_id)

        with patch("apps.hr.services.payroll_wage_import._save_prepared_wage_standard", side_effect=save):
            rejected = commit_wage_import(**inputs, preview_token=token)
        self.assertFalse(rejected["committed"])
        self.assertEqual(rejected["rows"][1]["messages"], ["并发来源冲突。"])
        self.assertTrue(all("wage_standard_id" not in row for row in rejected["rows"]))
        self.assertFalse(WageStandard.objects.exists())
        self.assertFalse(WageStandardItem.objects.exists())

        competing = self._manual(self.second, confirmed=True)
        stale = commit_wage_import(**inputs, preview_token=token)
        self.assertFalse(stale["committed"])
        self.assertIn("已确认工资标准适用期存在重叠", stale["rows"][1]["messages"][0])
        self.assertEqual(list(WageStandard.objects.values_list("pk", flat=True)), [competing.pk])

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_inputs_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_isolated_xlsx_template_and_http_import_lead_to_existing_per_standard_confirmation(self):
        path = "/api/preview/payroll-inputs/wage-import/"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            template = self.client.get(path + "template/")
            self.assertEqual(template.status_code, 200)
            self.assertIn("mboss-wage-standards-v1.xlsx", template["Content-Disposition"])
            self.assertIn("no-store", template["Cache-Control"])
            workbook = load_workbook(BytesIO(template.content))
            sheet = workbook[WAGE_IMPORT_SHEET]
            self.assertEqual(tuple(cell.value for cell in sheet[1]), WAGE_IMPORT_COLUMNS)
            sheet.append(self._row("first"))
            data = {"source_record_key": "ledger", "source_version_key": "v1", "workbook_data": _encode_workbook(workbook)}
            preview = self.client.post(path + "preflight/", data, content_type="application/json")
            self.assertEqual(preview.status_code, 200)
            self.assertIn("no-store", preview["Cache-Control"])
            self.assertTrue(preview.json()["ok"], preview.json())
            self.assertFalse(WageStandard.objects.exists())
            self.assertEqual(self.client.post(path + "commit/", data, content_type="application/json").status_code, 400)
            payload = {**data, "preview_token": preview.json()["preview_token"]}
            result = self.client.post(path + "commit/", payload, content_type="application/json")
            self.assertTrue(result.json()["committed"], result.json())
            self.assertIn("no-store", result["Cache-Control"])
            record = WageStandard.objects.get()
            self.assertEqual((result.json()["rows"][0]["wage_standard_id"], record.status_code), (record.pk, RecordStatus.DRAFT))
            confirm = self.client.post(f"/api/preview/wage-standards/{record.pk}/confirm/",
                                       {"employee_id": self.first.employee_id}, content_type="application/json")
            self.assertEqual(confirm.json()["status_code"], "CONFIRMED")
            self.assertEqual(self.client.get(path + "template/", REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_isolated"):
            self.assertEqual(self.client.post(path + "preflight/", data, content_type="application/json").status_code, 404)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="wage-import-test", MBOSS_PAYROLL_KEYS={"wage-import-test": b64encode(b"w" * 32).decode()})
class ConcurrentPayrollWageImportTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_exact_replay_registers_one_version_per_group(self):
        start = date(2026, 11, 1)
        assignment = AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = WAGE_IMPORT_SHEET
        sheet.append(WAGE_IMPORT_COLUMNS)
        for number in ("S0002", "S0001"):
            job = hire_employee(full_name="并发工资导入样例", hired_on=start, employee_no=number, assignment=assignment)
            sheet.append((number, job.employee_no, start, None, "BASE", "基本工资", "200.00", "PRORATE", None, None))
        inputs = {"source_record_key": "concurrent", "source_version_key": "v1", "workbook_data": _encode_workbook(workbook)}
        preview = preflight_wage_import(**inputs)
        self.assertTrue(preview["ok"], preview)
        started = Barrier(2)

        def commit():
            close_old_connections()
            try:
                started.wait(timeout=10)
                return commit_wage_import(**inputs, preview_token=preview["preview_token"])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts = [workers.submit(commit) for _ in range(2)]
            outcomes = [attempt.result(timeout=25) for attempt in attempts]
        self.assertTrue(all(result["committed"] for result in outcomes), outcomes)
        self.assertEqual({tuple(row["status"] for row in result["rows"]) for result in outcomes},
                         {("READY", "READY"), ("REUSE", "REUSE")})
        self.assertEqual([row["wage_standard_id"] for row in outcomes[0]["rows"]],
                         [row["wage_standard_id"] for row in outcomes[1]["rows"]])
        self.assertEqual(WageStandard.objects.count(), 2)
