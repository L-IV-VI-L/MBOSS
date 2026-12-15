"""按员工花名册八列表头首次入职，验证真实 XLSX、关联、整批回退和权限。"""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from io import BytesIO
from threading import Barrier

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from openpyxl import Workbook, load_workbook

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee, Employment, Position, RosterImportSource
from apps.hr.services.employee_profiles import read_employee_contacts
from apps.hr.services.employee_numbers import change_employee_number
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
from apps.hr.services.roster_import import commit_roster_import, preflight_roster_import
from apps.hr.services.roster_upload import MAX_ROWS, UPLOAD_HEADERS, build_upload_template
from apps.hr.services.withdraw_hire import withdraw_unused
from apps.hr.tests.attendance_file_samples import workbook as attendance_workbook
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.rbac.models import Role
from apps.rbac.services.authorization import assign_role
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.job_provisioning import sync_job_roles
from apps.rbac.services.registry import get_catalog


def workbook(*rows, headers=UPLOAD_HEADERS, padded=False, second=False, legacy=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "通讯录导出"
    sheet.append(["公司在职人员"])
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    if padded:
        sheet["C3"].number_format = "0000"
    if second:
        book.copy_worksheet(sheet)
    if legacy:
        book.create_sheet("首次入职").append(["原人员行标识", "姓名", "部门编码", "岗位编码", "用工类型", "入职日期"])
    output = BytesIO()
    book.save(output)
    book.close()
    return {"workbook_data": b64encode(output.getvalue()).decode(), "source_record_key": ""}


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class UploadTests(TestCase):
    def setUp(self):
        self.dept = Department.objects.create(code="OPS", name="运营部")
        self.job = Position.objects.create(department=self.dept, code="HOST", name="主播", default_grade_level=3)
        self.assignment = AssignmentDetails(department_id=self.dept.pk, position_id=self.job.pk, employment_type_code="REGULAR")
        self.child = ["测试成员", 13900000003, "0012", "全职", "运营部", "主播", "测试主管", "2024/1/8"]
        self.boss = ["测试主管", "", "Lead-3", "正式员工", "运营部", "主播", "", date(2023, 3, 1)]

    def send(self, params):
        preview = preflight_roster_import(**params)
        self.assertTrue(preview["ok"], preview)
        report = commit_roster_import(**params, preview_token=preview["preview_token"])
        self.assertTrue(report["committed"], report)
        return report["rows"]

    def test_template_and_reordered_padded_number_manager_later_and_replay(self):
        book = load_workbook(BytesIO(build_upload_template()))
        self.assertEqual(list(book.active.values), [UPLOAD_HEADERS])
        self.assertEqual(book.active.column_dimensions["C"].number_format, "@")
        book.close()
        params = workbook([*self.child[:2], 12, *self.child[3:]], self.boss, padded=True)
        preview = preflight_roster_import(**params)
        self.assertTrue(preview["ok"], preview)
        self.assertFalse(Employee.objects.exists())
        self.assertNotIn("13900000003", str(preview))
        rows = self.send(params)
        self.assertEqual([(r["line"], r["employee_no"]) for r in rows], [(3, "0012"), (4, "Lead-3")])
        job = Employment.objects.get(employee_no="0012")
        self.assertEqual(job.hired_on, date(2024, 1, 8))
        assigned = job.assignments.get()
        self.assertEqual((assigned.position, assigned.job_title, assigned.position_grade_level, assigned.manager_employee_id),
                         (self.job, "主播", 3, rows[1]["employee_id"]))
        self.assertEqual(read_employee_contacts(job.employee_id)["mobile"], "13900000003")
        again = self.send(workbook(self.boss[::-1], self.child[::-1], headers=UPLOAD_HEADERS[::-1]))
        self.assertEqual([r["status"] for r in again], ["REUSE", "REUSE"])
        self.assertEqual(self.send(workbook(self.child))[0]["status"], "REUSE")
        conflict = preflight_roster_import(**workbook(["修改姓名", *self.child[1:]]))
        self.assertIn("资料不一致", str(conflict["rows"]))
        self.assertEqual((Employee.objects.count(), RosterImportSource.objects.count()), (2, 2))

    def test_manual_numbering_still_skips_occupied_and_keeps_legacy_guard(self):
        self.send(workbook([*self.boss[:2], "jglygr20240101", *self.boss[3:]]))
        manual = dict(full_name="另一个人", hired_on=date(2024, 1, 1), assignment=self.assignment)
        with self.assertRaises(ValidationError):
            hire_employee(employee_no="manual", **manual)
        job = hire_employee(**manual)
        self.assertEqual(job.employee_no, "jglygr20240101-02")
        leave_employment(employment_id=job.pk, left_on=date(2024, 1, 2))
        conflict = preflight_roster_import(**workbook([*self.boss[:2], job.employee_no, *self.boss[3:]]))
        self.assertIn("任用历史", str(conflict["rows"]))

    def test_mixed_numbers_preview_replay_and_auto_numbered_manager_last(self):
        """四类用工均可不填工号、手机。为整批手填号码留位后，按姓名绑定表尾的上级。"""
        members = [[("张三", "赵四", "郑爽")[n-1], "", None, kind, "运营部", "主播", "测试主管", "2024-01-08"]
                   for n, kind in enumerate(("实习生", "兼职", "试用期"), 1)]
        reserved = ["保留原工号", "", "jgzs20240108", "正式员工", "运营部", "主播", "", "2024-01-09"]
        manager = [*self.boss[:2], "", *self.boss[3:]]
        data = workbook(*members, reserved, manager)
        first = preflight_roster_import(**data)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["rows"], preflight_roster_import(**data)["rows"])
        self.job.refresh_from_db()
        self.assertEqual(self.job.last_employee_sequence, 0)
        self.assertFalse(Employment.objects.exists())
        auto = [row for row in first["rows"] if row.get("auto_number")]
        self.assertEqual([row["line"] for row in auto], [3, 4, 5, 7])
        self.assertTrue(all(row["input_employee_no"] == "" for row in auto))
        self.assertEqual({row["suggested_employee_no"] for row in auto},
                         {"jgzs20240108-02", "jgzs20240108-03", "jgzs20240108-04", "jgcszg20230301"})

        report = commit_roster_import(**data, preview_token=first["preview_token"])
        self.assertTrue(report["committed"], report)
        numbers = {row["full_name"]: row["employee_no"] for row in report["rows"]}
        self.assertEqual(numbers[reserved[0]], reserved[2])
        for row in auto:
            self.assertEqual(numbers[row["full_name"]], row["suggested_employee_no"])
        manager_id = Employment.objects.get(employee_no=numbers[manager[0]]).employee_id
        for member in members:
            hire = Assignment.objects.get(employment__employee_no=numbers[member[0]])
            self.assertEqual(hire.manager_employee_id, manager_id)

        # 换行序重传也要按本人复用。再手动办理下一位，检查避开本批号码。
        replay = self.send(workbook(manager, reserved, *reversed(members)))
        self.assertEqual([row["status"] for row in replay], ["REUSE"] * 5)
        self.assertEqual({row["full_name"]: row["employee_no"] for row in replay}, numbers)
        self.assertEqual(Employee.objects.count(), 5)
        manual = hire_employee(full_name="张珊", hired_on=date(2024, 1, 8), assignment=self.assignment)
        self.assertEqual(manual.employee_no, "jgzs20240108-05")

    def test_preview_number_taken_before_commit_needs_new_preview(self):
        params = workbook([*self.boss[:2], "", *self.boss[3:]])
        first = preflight_roster_import(**params)
        manual = hire_employee(full_name="陈思志刚", hired_on=date(2023, 3, 1), assignment=self.assignment)
        self.assertEqual(first["rows"][0]["suggested_employee_no"], manual.employee_no)
        stale = commit_roster_import(**params, preview_token=first["preview_token"])
        self.assertFalse(stale["committed"])
        self.assertEqual(Employee.objects.count(), 1)
        self.assertFalse(RosterImportSource.objects.exists())
        self.assertEqual(self.send(params)[0]["employee_no"], "jgcszg20230301-02")

    def test_numberless_duplicate_identity_cannot_create_another_hire(self):
        """同名同日入职且未填工号时，不能因换行或改用工类型再建档。"""
        person = [*self.boss[:2], "", *self.boss[3:]]
        duplicate = preflight_roster_import(**workbook(person, person))
        self.assertFalse(duplicate["ok"])
        self.assertIsNone(duplicate["preview_token"])
        self.send(workbook(person))
        changed = [*person[:3], "兼职", *person[4:]]
        conflict = preflight_roster_import(**workbook(changed))
        self.assertFalse(conflict["ok"])
        self.assertIsNone(conflict["preview_token"])
        self.assertEqual(Employment.objects.count(), 1)

    def test_ambiguous_existing_managers_resolve_by_number_and_ignore_optional_sequence(self):
        for number in ("A", "B"):
            hire_employee(full_name="测试主管", employee_no=number, hired_on=date(2023, 1, 1),
                          assignment=AssignmentDetails(self.dept.pk, "主播", "REGULAR"))
        self.assertIn("重名", str(preflight_roster_import(**workbook(self.child))))
        row = [*self.child[:6], "业务序列", "B", "2024年2月3日"]
        self.send(workbook(row, headers=(*UPLOAD_HEADERS[:6], "序列", *UPLOAD_HEADERS[6:])))
        assigned = Assignment.objects.get(employment__employee_no="0012")
        self.assertEqual(assigned.manager_employee_id, Employment.objects.get(employee_no="B").employee_id)
        self.assertIsNone(assigned.grade_code)

    def test_missing_manager_points_to_actual_column_and_row(self):
        for row, headers, cell in ((self.child, UPLOAD_HEADERS, "G3"), (self.child[::-1], UPLOAD_HEADERS[::-1], "B3")):
            report = preflight_roster_import(**workbook(row, headers=headers))
            self.assertIn(cell + " 找不到直属上级。部门和岗位已匹配。", report["rows"][0]["messages"][0])
            self.assertIsNone(report["preview_token"])

    def test_number_can_be_filled_back_and_existing_import_can_be_replayed_without_number(self):
        person = [*self.boss[:2], "", *self.boss[3:]]
        number = self.send(workbook(person))[0]["employee_no"]
        explicit = [*person[:2], number, *person[3:]]
        self.assertEqual(self.send(workbook(explicit))[0]["status"], "REUSE")
        other = ["另一主管", "", "Z0002", *person[3:]]
        self.send(workbook(other))
        other[2] = None
        self.assertEqual(self.send(workbook(other))[0]["status"], "REUSE")
        self.assertEqual(Employee.objects.count(), 2)
        self.assertEqual(RosterImportSource.objects.count(), 2)

    def test_partial_reupload_blank_after_withdrawing_explicit_number_keeps_old_number_reserved(self):
        admin = User.objects.create_superuser("roster-withdraw-admin", PASSWORD, must_change_password=False)
        explicit = [*self.boss[:2], "jgcszg20230301", *self.boss[3:]]
        prior = self.send(workbook(explicit))[0]
        withdraw_unused(Assignment.objects.get(employment_id=prior["employment_id"]), admin, "撤销测试录入")
        # 原表原工号不可复建。清空旧手填号后可独立预排新号，原自动生成的来源不得重放复活。
        self.assertFalse(preflight_roster_import(**workbook(explicit))["ok"])
        blank = [*self.boss[:2], "", *self.boss[3:]]
        invalid = [*self.child[:5], "", *self.child[6:]]
        params = workbook(blank, invalid)
        report = preflight_roster_import(**params)
        self.assertEqual([row["status"] for row in report["rows"]], ["READY", "ERROR"])
        self.assertEqual(Employee.objects.count(), 0)
        saved = commit_roster_import(**params, preview_token=report["partial_token"], allow_partial=True)
        self.assertTrue(saved["committed"], saved)
        fresh = saved["rows"][0]
        self.assertEqual(fresh["employee_no"], "jgcszg20230301-02")
        self.assertNotEqual(fresh["employee_id"], prior["employee_id"])
        self.assertEqual(self.send(workbook(blank))[0]["status"], "REUSE")
        withdraw_unused(Assignment.objects.get(employment_id=fresh["employment_id"]), admin, "撤销后再次核对")
        self.assertFalse(preflight_roster_import(**workbook(blank))["ok"])
        self.assertFalse(Employee.objects.exists())

    def test_after_renumber_replay_original_blank_and_new_number_without_recreating(self):
        person = [*self.boss[:2], "", *self.boss[3:]]
        first = self.send(workbook(person))[0]
        change_employee_number(employment_id=first["employment_id"], employee_no="00027")
        for number in (None, "00027"):
            person[2] = number
            row = self.send(workbook(person))[0]
            self.assertEqual((row["status"], row["employee_no"]), ("REUSE", "00027"))
        person[2] = first["employee_no"]
        self.assertFalse(preflight_roster_import(**workbook(person))["ok"])
        self.assertEqual(Employee.objects.count(), 1)

    def test_manager_and_child_can_both_change_number_without_breaking_original_replay(self):
        data = workbook([*self.child[:2], None, *self.child[3:]], [*self.boss[:2], None, *self.boss[3:]])
        child, manager = self.send(data)
        change_employee_number(employment_id=manager["employment_id"], employee_no="010")
        change_employee_number(employment_id=child["employment_id"], employee_no="011")
        replay = self.send(data)
        self.assertEqual([(r["status"], r["employee_no"]) for r in replay], [("REUSE", "011"), ("REUSE", "010")])
        self.assertEqual(Assignment.objects.get(employment_id=child["employment_id"]).manager_employee_id,
                         manager["employee_id"])
        self.assertEqual(Employee.objects.count(), 2)

    def test_bad_skip_selections_and_existing_manager_cannot_be_overwritten(self):
        data = workbook(self.child, self.boss)
        for invalid in ([True], [1], [3, 3], ["3"], 3, None, [3], [9]):
            self.assertFalse(preflight_roster_import(**data, skip_manager_lines=invalid)["ok"])
        saved = self.send(data)
        missing = [*self.child[:6], "未匹配上级", self.child[7]]
        report = preflight_roster_import(**workbook(missing), skip_manager_lines=[3])
        self.assertIn("编辑档案", str(report["rows"]))
        self.assertEqual(Assignment.objects.get(employment_id=saved[0]["employment_id"]).manager_employee_id,
                         saved[1]["employee_id"])

    def test_skip_unmatched_manager_must_be_explicit_per_row_and_bound_to_preview(self):
        """相同的上级文本也要按 Excel 物理行逐人确认，变更选择后旧预检不得提交。"""
        other = ["另一位", "", "", *self.child[3:]]
        data = workbook(self.child, other)
        initial = preflight_roster_import(**data)
        self.assertTrue(all(row["can_skip_manager"] for row in initial["rows"]))
        self.assertIsNone(initial["preview_token"])
        partial = preflight_roster_import(**data, skip_manager_lines=[3])
        self.assertTrue(partial["rows"][0]["manager_skipped"])
        self.assertEqual(partial["rows"][1]["status"], "ERROR")
        self.assertIsNone(partial["preview_token"])
        chosen = dict(data, skip_manager_lines=[3, 4])
        confirmed = preflight_roster_import(**chosen)
        self.assertTrue(confirmed["ok"], confirmed)
        token = confirmed["preview_token"]
        self.assertFalse(commit_roster_import(**data, preview_token=token)["committed"])
        self.assertFalse(commit_roster_import(**data, skip_manager_lines=[3], preview_token=token)["committed"])
        self.assertFalse(Employee.objects.exists())
        committed = commit_roster_import(**chosen, preview_token=token)
        self.assertTrue(committed["committed"], committed)
        self.assertEqual(Assignment.objects.filter(manager_employee_id=None).count(), 2)
        self.assertEqual([row["status"] for row in self.send(chosen)], ["REUSE", "REUSE"])
        self.assertEqual(Employee.objects.count(), 2)

    def test_skip_cannot_override_ambiguous_self_or_circular_manager(self):
        same_name = [*self.boss[:2], "OTHER", *self.boss[3:7], date(2023, 4, 1)]
        for rows in ((self.child, self.boss, same_name),
                     ([*self.child[:6], self.child[0], self.child[7]],),
                     (self.child, [*self.boss[:6], self.child[2], self.boss[7]])):
            with self.subTest(rows=rows):
                data = workbook(*rows)
                initial = preflight_roster_import(**data)
                self.assertFalse(initial["ok"])
                self.assertFalse(initial["rows"][0].get("can_skip_manager"))
                forced = preflight_roster_import(**data, skip_manager_lines=[3])
                self.assertFalse(forced["ok"])
                self.assertIsNone(forced["preview_token"])

    def test_bad_rows_and_header_errors_block_all_writes(self):
        for index, value, message in (
            (0, "=1+2", "公式"), (1, "100", "手机号"), (2, "lead-3", "重复"), (0, "", "请填写姓名"),
            (2, 1234567890123456, "文本"), (3, "其他", "人员类型"), (4, "运营二部", "部门"),
            (5, "行政", "岗位"), (6, "测试成员", "本人"), (6, "找不到", "直属上级"), (7, "2024-2-30", "日期"),
        ):
            with self.subTest(index=index, message=message):
                row = self.child.copy()
                row[index] = value
                preview = preflight_roster_import(**workbook(row, self.boss))
                self.assertIsNone(preview["preview_token"])
                self.assertIn(message, str(preview["rows"][0]["messages"]))
        cycle = preflight_roster_import(**workbook(self.child, [*self.boss[:6], "0012", self.boss[7]]))
        self.assertTrue(all("循环" in str(row["messages"]) for row in cycle["rows"]))
        for bad in (workbook(headers=UPLOAD_HEADERS[:-1]), workbook(headers=(*UPLOAD_HEADERS, "姓名")),
                    workbook(self.child, second=True), workbook(self.boss, legacy=True), workbook(self.boss + ["额外数据"])):
            self.assertFalse(preflight_roster_import(**bad)["ok"])
        self.assertFalse(Employee.objects.exists())

    def test_partial_upload_excludes_all_failed_manager_dependencies_and_cycles(self):
        """最上级行手机错误时逐级拦下所有下属，循环和失败行都不参与实际写入。"""
        grandchild = ["下属的下属", "", "J-1", *self.child[3:6], self.child[0], self.child[7]]
        bad_manager = [self.boss[0], "123", *self.boss[2:]]
        cycle_a = ["循环一", "", "C-1", *self.child[3:6], "C-2", self.child[7]]
        cycle_b = ["循环二", "", "C-2", *self.child[3:6], "C-1", self.child[7]]
        ready = ["独立人员", "", "R-1", *self.boss[3:]]
        params = workbook(grandchild, self.child, bad_manager, cycle_a, cycle_b, ready)
        preview = preflight_roster_import(**params)
        self.assertEqual([r["status"] for r in preview["rows"]], ["ERROR"] * 5 + ["READY"])
        for index, hint in enumerate(("第 4 行", "第 5 行", "手机号", "循环", "循环")):
            self.assertIn(hint, preview["rows"][index]["messages"][0])
        result = commit_roster_import(**params, preview_token=preview["partial_token"], allow_partial=True)
        self.assertTrue(result["committed"], result)
        self.assertEqual(Employment.objects.get().employee_no, "R-1")
        self.assertEqual(RosterImportSource.objects.get().first_row_number, 8)

    def test_partial_upload_keeps_failed_namesakes_ambiguous_until_manager_number_is_supplied(self):
        """同名上级一位缺职务时，不把下属改绑给唯一通过的人，已在职也一样。"""
        other = [*self.boss[:2], "Lead-4", *self.boss[3:5], "", "", self.boss[7]]
        params = workbook(self.child, self.boss, other)
        preview = preflight_roster_import(**params)
        self.assertEqual([r["status"] for r in preview["rows"]], ["ERROR", "READY", "ERROR"])
        self.assertIn("重名", preview["rows"][0]["messages"][0])
        self.assertIn("第 4、5 行", preview["rows"][0]["messages"][0])
        self.assertFalse(preview["rows"][0].get("can_skip_manager"))
        saved = commit_roster_import(**params, preview_token=preview["partial_token"], allow_partial=True)
        self.assertTrue(saved["committed"])
        manager = Employment.objects.get()
        self.assertEqual(manager.employee_no, self.boss[2])
        for number in ("Lead-4", ""):
            other[2] = number
            blocked = preflight_roster_import(**workbook(self.child, other))
            self.assertIn("重名", blocked["rows"][0]["messages"][0])
            self.assertNotIn("partial_token", blocked)
        resolved = workbook([*self.child[:6], self.boss[2], self.child[7]], other)
        token = preflight_roster_import(**resolved)["partial_token"]
        self.assertTrue(commit_roster_import(**resolved, preview_token=token, allow_partial=True)["committed"])
        assigned = Assignment.objects.get(employment__employee_no=self.child[2])
        self.assertEqual(assigned.manager_employee_id, manager.employee_id)

    def test_partial_upload_reserves_numbers_even_if_other_columns_failed(self):
        """错误行的手填工号仍须去重和预留，补齐职务后重传不会撞上自动取号。"""
        broken = ["另一员工", "", self.boss[2].upper(), *self.boss[3:5], "", "", self.boss[7]]
        conflict = preflight_roster_import(**workbook(self.boss, broken))
        self.assertIn("工号在本文件中重复", conflict["rows"][0]["messages"][0])
        self.assertNotIn("partial_token", conflict)
        auto = [*self.boss[:2], "", *self.boss[3:]]
        broken[2] = "JGCSZG20230301"
        data = workbook(auto, broken)
        preview = preflight_roster_import(**data)
        self.assertEqual(preview["rows"][0]["suggested_employee_no"], "jgcszg20230301-02")
        self.assertTrue(commit_roster_import(**data, preview_token=preview["partial_token"], allow_partial=True)["committed"])
        broken[5] = self.boss[5]
        saved = self.send(workbook(auto, broken))
        self.assertEqual([row["status"] for row in saved], ["REUSE", "READY"])
        self.assertEqual(saved[1]["employee_no"], broken[2])

    def test_partial_upload_accepts_shared_manager_and_honors_skip_and_preview(self):
        """上级排在两位下属之后，另有找不到上级的行。勾选或他人抢先写入后均要重新预检。"""
        sibling = ["另一成员", "", None, *self.child[3:]]
        missing = ["待核人员", "", "R-2", *self.child[3:6], "未找到", self.child[7]]
        params = workbook(self.child, sibling, self.boss, missing, [*missing[:2], "R-3", *missing[3:]])
        old = preflight_roster_import(**params)["partial_token"]
        chosen = dict(params, skip_manager_lines=[6])
        stale = commit_roster_import(**chosen, preview_token=old, allow_partial=True)
        self.assertFalse(stale["committed"])
        self.assertFalse(Employee.objects.exists())
        token = preflight_roster_import(**chosen)["partial_token"]
        manager = self.send(workbook(self.boss))[0]
        self.assertFalse(commit_roster_import(**chosen, preview_token=token, allow_partial=True)["committed"])
        self.assertEqual(Employee.objects.count(), 1)
        preview = preflight_roster_import(**chosen)
        saved = commit_roster_import(**chosen, preview_token=preview["partial_token"], allow_partial=True)
        self.assertTrue(saved["committed"], saved)
        self.assertEqual([row["status"] for row in saved["rows"]], ["READY", "READY", "REUSE", "READY", "ERROR"])
        self.assertEqual(Assignment.objects.filter(manager_employee_id=manager["employee_id"]).count(), 2)
        self.assertIsNone(Assignment.objects.get(employment__employee_no="R-2").manager_employee_id)
        self.assertFalse(Employment.objects.filter(employee_no="R-3").exists())
        self.assertIsNone(preflight_roster_import(**chosen).get("partial_token"))
        self.assertEqual(Employee.objects.count(), 4)

    def test_partial_upload_api_issues_receipts_only_for_valid_rows_and_audits_new_hires(self):
        """整表和部分令牌不得串用，错误行无回执，同上级多个下属只记录实际新增数。"""
        admin = User.objects.create_superuser("partialadmin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        user = create_operator(admin=admin, catalog=catalog, username="partialhr", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,),
            rights={"hr.employee": "view import", "hr.department": "view", "hr.position": "view"}, menus=("hr.employee",))
        self.assertEqual(sign_in(self.client, user.username).status_code, 200)
        path = "/api/hr/employees/import/"
        existing = ["原人员", "", "H-1", *self.boss[3:]]
        self.send(workbook(existing))
        sibling = ["另一成员", "", "H-2", *self.child[3:]]
        error = ["无效行", "", "H-3", *self.child[3:5], "无效岗位", "", self.child[7]]
        params = workbook(self.child, sibling, self.boss, existing, error)
        preview = submit(self.client, path+"preflight/", params).json()
        self.assertFalse(preview["ok"], preview)
        self.assertIsNone(preview["preview_token"])
        body = dict(params, preview_token=preview["partial_token"])
        self.assertFalse(submit(self.client, path+"commit/", body).json()["committed"])
        self.assertEqual(submit(self.client, path+"commit/", dict(body, allow_partial="true")).status_code, 400)
        self.assertEqual(Employee.objects.count(), 1)
        reply = submit(self.client, path+"commit/", dict(body, allow_partial=True)).json()
        self.assertTrue(reply["committed"], reply)
        self.assertFalse(reply["ok"])
        self.assertEqual([r["status"] for r in reply["rows"]], ["READY", "READY", "READY", "REUSE", "ERROR"])
        self.assertTrue(all("assignment_id" in r for r in reply["rows"][:-1]))
        self.assertNotIn("assignment_id", reply["rows"][-1])
        self.assertNotIn("13900000003", str(reply))
        self.assertEqual(AuditLog.objects.get(actor=user, resource_code="hr.employee.action.import").detail, {"count": 3})
        manager = Employment.objects.get(employee_no=self.boss[2])
        self.assertEqual(Assignment.objects.filter(manager_employee_id=manager.employee_id).count(), 2)
        self.assertFalse(submit(self.client, path+"commit/", dict(body, allow_partial=True)).json()["committed"])
        self.assertEqual(Employee.objects.count(), 4)

    def test_full_batch_uses_bulk_lookups_and_checks_the_limit(self):
        # 以模板允许的最大批量验证目录及人员查询不会随人数逐行增长。
        rows = [[f"测试人员{i}", None, f"No-{i:04}", "实习", self.dept.name, self.job.name,
                 "Lead-3", datetime(2024, 1, 1)] for i in range(MAX_ROWS)]
        sizes = []
        for data in (rows[:1], rows[:-1]):
            params = workbook(*data, self.boss)
            with CaptureQueriesContext(connection) as queries:
                preview = preflight_roster_import(**params)
            self.assertTrue(preview["ok"], preview["rows"][:1])
            self.assertEqual(preview["rows"][0]["hired_on"], "2024-01-01")
            sizes.append(len(queries))
        self.assertEqual(sizes[0], sizes[1])
        self.assertIn("200", preflight_roster_import(**workbook(*rows, self.boss))["file_error"])
        self.assertFalse(Employee.objects.exists())

    def test_catalog_changes_between_preview_and_commit_and_nonunique_names(self):
        params = workbook(self.boss)
        token = preflight_roster_import(**params)["preview_token"]
        Position.objects.filter(pk=self.job.pk).update(default_grade_level=4)
        result = commit_roster_import(**params, preview_token=token)
        self.assertIn("重新预检", result["file_error"])
        Position.objects.create(department=self.dept, code="OTHER", name="主播")
        self.assertIn("同名岗位", str(preflight_roster_import(**params)))
        Department.objects.create(code="ALT", name="运营部")
        self.assertIn("部门重名", str(preflight_roster_import(**params)))
        self.assertFalse(Employment.objects.exists())

    def test_full_hr_imports_another_department_and_previews_attendance(self):
        """单独分配全功能人事角色，使用另一部门已有的岗位，保留工号前导零。"""
        admin = User.objects.create_superuser("roster_root", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        sync_job_roles(apply=True)
        staff = Department.objects.create(name="人事部", code="HR")
        actor = User.objects.create_user("roster_full", PASSWORD, department=staff, must_change_password=False)
        assign_role(actor=admin, catalog=catalog, user_id=actor.pk, role_id=Role.objects.get(code="job_full_hr").pk)
        self.assertEqual(sign_in(self.client, actor.username).status_code, 200)
        path = "/api/hr/employees/import/"
        params = workbook(self.child, self.boss)
        preview = submit(self.client, path + "preflight/", params).json()
        self.assertTrue(preview.get("ok"), preview)
        result = submit(self.client, path + "commit/", dict(params, preview_token=preview["preview_token"])).json()
        self.assertTrue(result.get("committed"), result)
        self.assertEqual(result["rows"][0]["employee_no"], "0012")
        self.assertEqual(self.client.get("/api/hr/employees/").json()["count"], 2)
        sample = attendance_workbook([["月份", "姓名", "工号", "应出勤天数", "实际出勤天数"],
                                      ["2026-11", "测试成员", "0012", 20, 19]])
        response = submit(self.client, "/api/hr/attendance-months/file-preview/", {"workbook_data": sample})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["rows"]), 1)

    def test_scoped_api_uses_visible_names_and_never_returns_mobile(self):
        admin = User.objects.create_superuser("uploadadmin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        user = create_operator(admin=admin, catalog=catalog, username="uploadhr", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,),
            rights={"hr.employee": "view import", "hr.department": "view", "hr.position": "view"}, menus=("hr.employee",))
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client, username=user.username).status_code, 200)
        path = "/api/hr/employees/import/"
        self.assertEqual(client.get(path+"upload-template/").status_code, 200)
        outside = Department.objects.create(code="OUT", name="外部")
        Position.objects.create(department=outside, name="主播", code="OTHER")
        outside_boss = [*self.boss[:4], "外部", *self.boss[5:]]
        self.assertFalse(submit(client, path+"preflight/", workbook(outside_boss)).json()["ok"])
        hire_employee(full_name="测试主管", employee_no="OUT01", hired_on=date(2023, 1, 1),
                      assignment=AssignmentDetails(outside.pk, "主播", "REGULAR"))
        self.assertIn("找不到直属上级", str(submit(client, path+"preflight/", workbook(self.child)).json()))
        params = workbook(self.child, self.boss)
        pre = submit(client, path+"preflight/", params).json()
        self.assertTrue(pre.get("ok"), pre)
        response = submit(client, path+"commit/", dict(params, preview_token=pre["preview_token"])).json()
        self.assertTrue(response.get("committed"), response)
        self.assertEqual(response["rows"][0]["employee_no"], "0012")
        self.assertNotIn("13900000003", str((pre, response)))
        # 预检通过后收回写入手机号的授权，令牌不能替代本次提交的授权。
        from apps.hr.declaration import EMPLOYEE_REQUIRED
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations
        params = workbook(["新人员", "13900000004", "E0004", "正式", "运营部", "主播", "", date(2024, 1, 1)])
        preview = submit(client, path+"preflight/", params).json()
        self.assertTrue(preview["ok"])
        grants = (
            GrantRule("hr.employee.action.import", "DEPT", fields=tuple(
                FieldRule("hr.employee.field."+key, can_write=True) for key in (*EMPLOYEE_REQUIRED, "employee_no", "job_title"))),
            GrantRule("hr.department.action.view", "DEPT", fields=tuple(
                FieldRule("hr.department.field."+key, "PLAIN") for key in ("name", "code", "is_active"))),
            GrantRule("hr.position.action.view", "DEPT", fields=tuple(
                FieldRule("hr.position.field."+key, "PLAIN") for key in ("name", "code", "department_id", "is_active"))),
        )
        role = Role.objects.get(code=user.username)
        replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=(), grants=grants)
        self.assertEqual(submit(client, path+"commit/", dict(params, preview_token=preview["preview_token"])).status_code, 403)
        self.assertFalse(Employment.objects.filter(employee_no="E0004").exists())
        self.assertTrue(submit(client, path+"preflight/", workbook([*self.boss[:2], "E0004", *self.boss[3:]])).json()["ok"])
        hidden = submit(client, path+"preflight/", workbook(["无号新员工", "", None, *self.boss[3:]])).json()
        self.assertTrue(hidden["ok"])
        self.assertNotIn("suggested_employee_no", hidden["rows"][0])


class ConcurrentUploadTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_racing_uploads_cannot_silently_switch_previewed_numbers(self):
        dept = Department.objects.create(code="OPS", name="运营部")
        job = Position.objects.create(department=dept, code="HOST", name="主播")
        barrier = Barrier(2)

        def upload(name):
            close_old_connections()
            try:
                data = workbook([name, "", "", "兼职", "运营部", "主播", "", "2025-12-01"])
                preview = preflight_roster_import(**data)
                self.assertEqual(preview["rows"][0]["suggested_employee_no"], "jgzs20251201")
                barrier.wait(timeout=15)
                return commit_roster_import(**data, preview_token=preview["preview_token"])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(upload, ("张三", "赵四")))
        self.assertEqual(sum(r["committed"] for r in results), 1)
        self.assertIn("重新预检", next(r["file_error"] for r in results if not r["committed"]))
        self.assertEqual(Employment.objects.get().employee_no, "jgzs20251201")
        self.assertEqual(Employee.objects.count(), 1)
        job.refresh_from_db()
        self.assertEqual(job.last_employee_sequence, 0)
