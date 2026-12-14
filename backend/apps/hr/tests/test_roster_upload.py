"""按员工花名册八列表头首次入职，验证真实 XLSX、关联、整批回退和权限。"""

from base64 import b64encode
from datetime import date, datetime
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from openpyxl import Workbook, load_workbook

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee, Employment, Position, RosterImportSource
from apps.hr.services.employee_profiles import read_employee_contacts
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
from apps.hr.services.roster_import import commit_roster_import, preflight_roster_import
from apps.hr.services.roster_upload import MAX_ROWS, UPLOAD_HEADERS, build_upload_template
from apps.hr.tests.attendance_file_samples import workbook as attendance_workbook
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
        self.send(workbook([*self.boss[:2], "OPS.HOST.0001", *self.boss[3:]]))
        manual = dict(full_name="另一个人", hired_on=date(2024, 1, 1), assignment=self.assignment)
        with self.assertRaises(ValidationError):
            hire_employee(employee_no="manual", **manual)
        job = hire_employee(**manual)
        self.assertEqual(job.employee_no, "OPS.HOST.0002")
        leave_employment(employment_id=job.pk, left_on=date(2024, 1, 2))
        conflict = preflight_roster_import(**workbook([*self.boss[:2], job.employee_no, *self.boss[3:]]))
        self.assertIn("任用历史", str(conflict["rows"]))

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

    def test_bad_rows_and_header_errors_block_all_writes(self):
        for index, value, message in (
            (0, "=1+2", "公式"), (1, "100", "手机号"), (2, "lead-3", "重复"), (2, "", "请填写工号"),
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
