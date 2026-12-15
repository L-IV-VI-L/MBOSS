"""固定首次入职工作簿的只读预检、原子取号和来源重放。"""

import re
from base64 import b64encode
from datetime import date
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from openpyxl import Workbook, load_workbook

from apps.hr.models import Assignment, Employee, Employment, Position, RosterImportSource
from apps.hr.services.employment import AssignmentDetails, leave_employment, rehire_employee
from apps.hr.services.positions import create_position
from apps.hr.services.roster_import import (
    MAX_ROWS, ROSTER_IMPORT_COLUMNS, ROSTER_IMPORT_SHEET, _register_hire, commit_roster_import, preflight_roster_import,
)
from apps.org.models import Department
from apps.org.services.departments import create_department


class RosterImportTests(TestCase):
    start = date(2026, 11, 3)

    def setUp(self):
        self.department = Department.objects.create(code="ops", name="运营一组")
        self.position = Position.objects.create(department=self.department, code="HOST", name="主播")
        self.other = Department.objects.create(code="SUP", name="支持组")
        self.other_position = Position.objects.create(department=self.other, code="CONTROL", name="场控")

    def _row(self, line, **overrides):
        values = dict(zip(ROSTER_IMPORT_COLUMNS, (line, "导入同名样例", "ops", "HOST", "REGULAR", self.start), strict=True))
        values.update(overrides)
        return [values[key] for key in ROSTER_IMPORT_COLUMNS]

    def _inputs(self, *rows, key="hr/first-hires", title=ROSTER_IMPORT_SHEET, columns=ROSTER_IMPORT_COLUMNS):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = title
        sheet.append(columns)
        for row in rows:
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        workbook.close()
        return {"source_record_key": key, "workbook_data": b64encode(output.getvalue()).decode()}

    def test_workbench_import_checks_scope_fields_replay_and_revocation(self):
        """普通经办可导入本部门；未知岗位整批回退，撤权后的预检不能提交。"""
        from django.test import Client
        from apps.core.models import User
        from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.rbac.services.catalog import synchronize_catalog
        from apps.rbac.services.registry import get_catalog
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            admin = User.objects.create_superuser("batchadmin", PASSWORD, must_change_password=False)
            catalog = get_catalog()
            synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
            user = create_operator(admin=admin, catalog=catalog, username="batchhr", password=PASSWORD,
                department=self.department, department_ids=(self.department.pk,),
                rights={"hr.employee": "view import", "hr.department": "view", "hr.position": "view"},
                menus=("hr.employee",))
            client = Client(enforce_csrf_checks=True)
            self.assertEqual(sign_in(client, username=user.username).status_code, 200)
            path = "/api/hr/employees/import/"
            inputs = self._inputs(self._row("001"))
            bad = self._inputs(self._row("001"), self._row("002", department_code="SUP", position_code="CONTROL"))
            self.assertFalse(submit(client, path+"preflight/", bad).json()["ok"])
            preview = submit(client, path+"preflight/", inputs).json()
            self.assertTrue(preview["ok"], preview)
            self.assertEqual(preview["rows"][0], {
                "line": 2, "full_name": "导入同名样例", "department_code": "OPS", "position_code": "HOST",
                "employment_type_code": "REGULAR", "hired_on": self.start.isoformat(), "status": "READY", "messages": [],
            })
            self.assertFalse(Employment.objects.exists())
            body = dict(inputs, preview_token=preview["preview_token"])
            for expected in ("READY", "REUSE"):
                report = submit(client, path+"commit/", body).json()
                self.assertTrue(report["committed"], report)
                self.assertEqual(report["rows"][0]["status"], expected)
                job = Employment.objects.get()
                receipt = report["rows"][0]
                self.assertEqual((receipt["assignment_id"], receipt["employee_no"]), (job.assignments.get().pk, job.employee_no))
                self.assertEqual(client.get(f'/api/hr/employees/{receipt["assignment_id"]}/').json()["employee_no"], job.employee_no)
                self.assertFalse({"employee_id", "employment_id"}.intersection(receipt))
            from apps.hr.services.employee_profiles import read_employee_contacts
            from apps.hr.workbench_specs import PRIVATE_PROFILE
            columns = (*ROSTER_IMPORT_COLUMNS, *PRIVATE_PROFILE)
            extended = self._row("002") + ["90000000001", "样例住址", "样例联系人", "90000000002", "OTHER", "ID-SAMPLE-002"]
            duplicate_id = self._inputs(extended, ["003", *extended[1:]], columns=columns)
            duplicates = submit(client, path+"preflight/", duplicate_id).json()
            self.assertEqual([r["status"] for r in duplicates["rows"]], ["ERROR", "ERROR"])
            malformed = self._inputs([*extended[:-2], "CN_ID", "1234"], columns=columns)
            self.assertFalse(submit(client, path+"preflight/", malformed).json()["ok"])
            numeric = self._inputs([*extended[:-1], 123456789012345678], columns=columns)
            self.assertIn("文本", str(submit(client, path+"preflight/", numeric).json()["rows"][0]["messages"]))
            v2 = self._inputs(extended, columns=columns)
            invalid = submit(client, path+"preflight/", v2).json()
            self.assertFalse(invalid["ok"])
            self.assertIn("本人手机号", invalid["rows"][0]["messages"][0])
            # 生成严格校验之前已成功导入的同一来源行，随后恢复真实规则来验证重送。
            with patch("apps.hr.services.employee_profiles.is_mainland_mobile", return_value=True):
                preflight = submit(client, path+"preflight/", v2).json()
                self.assertTrue(preflight["ok"], preflight)
                saved = submit(client, path+"commit/", dict(v2, preview_token=preflight["preview_token"])).json()
            self.assertTrue(saved["committed"], saved)
            replay = submit(client, path+"preflight/", v2).json()
            self.assertTrue(replay["ok"], replay)
            self.assertTrue(set(PRIVATE_PROFILE).isdisjoint(replay["rows"][0]))
            reused = submit(client, path+"commit/", dict(v2, preview_token=replay["preview_token"])).json()
            self.assertTrue(reused["committed"], reused)
            self.assertEqual(reused["rows"][0]["status"], "REUSE")
            for value in extended[-6:]:
                self.assertNotIn(value, str(saved))
            employee = RosterImportSource.objects.get(source_line_key="002").employment.employee
            self.assertEqual(read_employee_contacts(employee.pk)["home_address"], "样例住址")
            self.assertEqual(employee.private_record.identity_type_code, "OTHER")
            conflict = self._inputs(self._row("003"), ["004", *extended[1:]], columns=columns)
            report = submit(client, path+"preflight/", conflict).json()
            self.assertEqual([r["status"] for r in report["rows"]], ["READY", "ERROR"])
            from apps.rbac.models import Role
            from apps.rbac.services.authorization import replace_authorizations
            from apps.hr.declaration import EMPLOYEE_REQUIRED
            from apps.rbac.services.authorization import GrantRule, FieldRule
            role = Role.objects.get(code=user.username)
            grants = [
                GrantRule("hr.employee.action.import", "DEPT", fields=tuple(
                    FieldRule("hr.employee.field."+key, can_write=True) for key in EMPLOYEE_REQUIRED)),
                GrantRule("hr.department.action.view", "DEPT", fields=tuple(
                    FieldRule("hr.department.field."+key, "PLAIN") for key in ("code", "is_active"))),
                GrantRule("hr.position.action.view", "DEPT", fields=tuple(
                    FieldRule("hr.position.field."+key, "PLAIN") for key in ("code", "department_id", "is_active"))),
            ]
            replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=(), grants=tuple(grants))
            personal = self._inputs(self._row("007") + [None]*6 + [0], columns=(*columns, "position_grade_level"))
            self.assertEqual(submit(client, path+"preflight/", personal).status_code, 403)
            blank = self._inputs(self._row("007") + [None]*7, columns=(*columns, "position_grade_level"))
            self.assertTrue(submit(client, path+"preflight/", blank).json()["ok"])
            mixed = self._inputs(self._row("005"), ["006", *extended[1:]], columns=columns)
            self.assertEqual(submit(client, path+"preflight/", mixed).status_code, 403)
            self.assertEqual(submit(client, path+"commit/", dict(v2, preview_token=preflight["preview_token"])).status_code, 403)
            blind = submit(client, path+"preflight/", blank).json()
            blind = submit(client, path+"commit/", dict(blank, preview_token=blind["preview_token"])).json()
            self.assertTrue(blind["committed"], blind)
            self.assertFalse({"assignment_id", "employee_no"}.intersection(blind["rows"][0]))
            # 重送旧行也按今天的工号字段权限返回。可打开任职档案的人仍可能只看到脱敏值。
            view = GrantRule("hr.employee.action.view", "DEPT", fields=tuple(
                FieldRule("hr.employee.field."+key, "PLAIN") for key in EMPLOYEE_REQUIRED
            ) + (FieldRule("hr.employee.field.employee_no", "MASKED"),))
            replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=(), grants=(*grants, view))
            masked = submit(client, path+"commit/", body).json()["rows"][0]
            self.assertEqual((masked["status"], masked["employee_no"]), ("REUSE", "***"))
            self.assertEqual(masked["assignment_id"], receipt["assignment_id"])
            # 返聘到另一个部门以后，合法重送首次入职仍只定位原任用。再次打开档案重新检查行权。
            leave_employment(employment_id=job.pk, left_on=date(2026, 11, 7))
            rehired = rehire_employee(employee_id=job.employee_id, hired_on=date(2026, 11, 8), assignment=AssignmentDetails(
                department_id=self.other.pk, position_id=self.other_position.pk, employment_type_code="REGULAR"))
            with patch("django.utils.timezone.localdate", return_value=date(2026, 11, 9)):
                history = submit(client, path+"commit/", body).json()["rows"][0]
                self.assertEqual(history, masked)
                self.assertEqual(client.get(f'/api/hr/employees/{rehired.assignments.get().pk}/').status_code, 403)
            replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=(), grants=())
            self.assertEqual(submit(client, path+"commit/", body).status_code, 403)
            self.assertEqual(client.get(f'/api/hr/employees/{receipt["assignment_id"]}/').status_code, 403)
            self.assertEqual(Employment.objects.count(), 4)

    def _submit(self, params):
        preview = preflight_roster_import(**params)
        self.assertTrue(preview["ok"], preview)
        result = commit_roster_import(**params, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"], result)
        return result

    def test_legacy_template_does_not_support_skipping_managers(self):
        data = self._inputs(self._row("first"))
        report = preflight_roster_import(**data, skip_manager_lines=[2])
        self.assertIn("只有八列", report["file_error"])
        self.assertFalse(Employee.objects.exists())

    def test_partial_import_is_explicit_and_rechecks_legacy_target_and_ready_set(self):
        """原模板的错误行不能阻拦显式确认的有效行，也不能在预检后自动变为可写。"""
        inputs = self._inputs(self._row("first"), self._row("second", position_code="MISSING"))
        preview = preflight_roster_import(**inputs)
        self.assertFalse(preview["ok"])
        self.assertIsNone(preview["preview_token"])
        token = preview["partial_token"]
        self.assertFalse(commit_roster_import(**inputs, preview_token=token)["committed"])
        self.assertFalse(commit_roster_import(**inputs, preview_token=None, allow_partial=True)["committed"])
        Position.objects.filter(pk=self.position.pk).update(default_grade_level=2)
        changed = commit_roster_import(**inputs, preview_token=token, allow_partial=True)
        self.assertIn("重新预检", changed["file_error"])
        token = preflight_roster_import(**inputs)["partial_token"]
        job = Position.objects.create(department=self.department, code="MISSING", name="补录岗位")
        stale = commit_roster_import(**inputs, preview_token=token, allow_partial=True)
        self.assertIn("重新预检", stale["file_error"])
        self.assertFalse(Employee.objects.exists())
        Position.objects.filter(pk=job.pk).update(is_active=False)
        result = commit_roster_import(**inputs, preview_token=token, allow_partial=True)
        self.assertTrue(result["committed"], result)
        self.assertFalse(result["ok"])
        self.assertEqual([row["status"] for row in result["rows"]], ["READY", "ERROR"])
        self.assertNotIn("employment_id", result["rows"][1])
        self.assertEqual(Assignment.objects.get().position_grade_level, 2)
        self.assertIsNone(preflight_roster_import(**inputs).get("partial_token"))
        Position.objects.filter(pk=job.pk).update(is_active=True)
        replay = self._submit(inputs)
        self.assertEqual([row["status"] for row in replay["rows"]], ["REUSE", "READY"])
        self.assertEqual(Employee.objects.count(), 2)

    def test_partial_import_rolls_back_ready_rows_if_one_write_fails(self):
        """预检失败行可以略过，已确认的通过行在实际写入中遇冲突必须一起回滚。"""
        inputs = self._inputs(self._row("first"), self._row("bad", full_name=""), self._row("last"))
        token = preflight_roster_import(**inputs)["partial_token"]

        def register(result, *args, **kwargs):
            if result["line"] == 4:
                raise ValidationError("写入期间资料已变动。")
            return _register_hire(result, *args, **kwargs)

        with patch("apps.hr.services.roster_import._register_hire", side_effect=register):
            failed = commit_roster_import(**inputs, preview_token=token, allow_partial=True)
        self.assertFalse(failed["committed"])
        self.assertEqual(failed["rows"][2]["messages"], ["写入期间资料已变动。"])
        self.assertTrue(all("employee_id" not in row for row in failed["rows"]))
        self.assertFalse(Employee.objects.exists())
        self.assertFalse(RosterImportSource.objects.exists())

    def test_generated_codes_match_the_correct_department_on_import(self):
        department = create_department(name="新建直播部")
        position = create_position(department_id=department.pk, name="场控")
        other_position = create_position(department_id=self.other.pk, name="场控")
        self.assertEqual(position.code, other_position.code)
        self._submit(self._inputs(self._row("line1", department_code=department.code, position_code=position.code)))
        employment = Employment.objects.get()
        self.assertEqual(employment.employee_no, "jgdrtmyl20261103")
        self.assertEqual(employment.assignments.get().position_id, position.pk)

    def test_preflight_does_not_write_and_import_uses_auto_numbers_for_distinct_same_names(self):
        inputs = self._inputs(self._row("00042"), [], self._row("person-02", hired_on=self.start.isoformat()))
        with CaptureQueriesContext(connection) as queries:
            preflight = preflight_roster_import(**inputs)
        self.assertTrue(preflight["ok"], preflight)
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertEqual([(row["line"], row["status"], row["hired_on"]) for row in preflight["rows"]],
                         [(2, "READY", self.start.isoformat()), (4, "READY", self.start.isoformat())])
        self.assertFalse(Employee.objects.exists())
        self.assertFalse(Employment.objects.exists())
        self.assertFalse(Assignment.objects.exists())
        self.assertFalse(RosterImportSource.objects.exists())
        self.position.refresh_from_db()
        self.assertEqual(self.position.last_employee_sequence, 0)

        result = commit_roster_import(**inputs, preview_token=preflight["preview_token"])
        self.assertTrue(result["committed"], result)
        first, second = result["rows"]
        self.assertNotEqual(first["employee_id"], second["employee_id"])
        self.assertEqual((first["employee_no"], second["employee_no"]), ("jgdrtmyl20261103", "jgdrtmyl20261103-02"))
        self.assertEqual(list(Employee.objects.values_list("full_name", flat=True)), ["导入同名样例"] * 2)
        self.assertEqual(
            list(Employment.objects.order_by("employee_no").values_list("episode_no", "employee_no", "hired_on")),
            [(1, "jgdrtmyl20261103", self.start), (1, "jgdrtmyl20261103-02", self.start)],
        )
        self.assertEqual(set(Assignment.objects.values_list("position_id", "department_id", "employment_type_code")),
                         {(self.position.pk, self.department.pk, Assignment.EmploymentType.REGULAR)})
        self.assertEqual(
            list(RosterImportSource.objects.order_by("first_row_number").values_list(
                "source_record_key", "source_line_key", "first_row_number", "employment_id",
            )),
            [("HR/FIRST-HIRES", "00042", 2, first["employment_id"]), ("HR/FIRST-HIRES", "PERSON-02", 4, second["employment_id"])],
        )
        self.position.refresh_from_db()
        self.assertEqual(self.position.last_employee_sequence, 0)

        replay = commit_roster_import(**inputs, preview_token=preflight["preview_token"])
        self.assertTrue(replay["committed"], replay)
        self.assertEqual([(row["status"], row["employee_id"], row["employee_no"]) for row in replay["rows"]],
                         [("REUSE", first["employee_id"], first["employee_no"]), ("REUSE", second["employee_id"], second["employee_no"])])
        self.assertEqual(Employee.objects.count(), 2)

    def test_reordered_rows_and_disabled_catalog_replay_prior_identity_and_changed_fact_is_rejected(self):
        result = self._submit(self._inputs(self._row("first"), self._row("second")))
        first, second = result["rows"]
        leave_employment(employment_id=first["employment_id"], left_on=date(2026, 11, 7))
        new_employment = rehire_employee(
            employee_id=first["employee_id"], hired_on=date(2026, 11, 8),
            assignment=AssignmentDetails(department_id=self.other.pk, position_id=self.other_position.pk,
                                         employment_type_code=Assignment.EmploymentType.REGULAR),
        )
        Position.objects.filter(pk=self.position.pk).update(is_active=False)
        moved = self._inputs(self._row("SECOND", department_code="OPS"), self._row("FIRST", employment_type_code="regular"), key="HR/FIRST-HIRES")
        replay = self._submit(moved)
        self.assertEqual([(row["status"], row["employee_id"]) for row in replay["rows"]],
                         [("REUSE", second["employee_id"]), ("REUSE", first["employee_id"])])
        self.assertEqual(replay["rows"][1]["employment_id"], first["employment_id"])
        self.assertNotEqual(replay["rows"][1]["employee_no"], new_employment.employee_no)
        changed = self._inputs(self._row("first", full_name="尝试改成另一身份"))
        report = preflight_roster_import(**changed)
        self.assertFalse(report["ok"])
        self.assertIn("已建立员工身份", report["rows"][0]["messages"][0])
        self.assertFalse(preflight_roster_import(**self._inputs(self._row("new")))["ok"])
        self.assertEqual(Employee.objects.count(), 2)

    def test_row_errors_cover_template_layout_duplicate_source_assignment_type_date_and_formula(self):
        with_extra_column = self._row("extra") + ["模板外字段"]
        inputs = self._inputs(
            self._row("dup"), self._row("DUP"), self._row("wrong-position", position_code=self.other_position.code),
            self._row("type", employment_type_code="UNKNOWN"), self._row("date", hired_on="2026/11/3"),
            self._row("formula", full_name="=1+1"), self._row("invalid-department", department_code="DOES-NOT-EXIST"),
            with_extra_column, self._row("blank-name", full_name="   "), self._row(42),
        )
        report = preflight_roster_import(**inputs)
        self.assertIsNone(report["preview_token"])
        self.assertFalse(report["ok"])
        self.assertEqual(report["rows"][3]["full_name"], "导入同名样例")
        self.assertEqual([row["line"] for row in report["rows"]], list(range(2, 12)))
        for row, message in zip(report["rows"], ["只能出现一次", "只能出现一次", "岗位编码", "用工类型", "YYYY-MM-DD",
                                                  "含公式", "部门编码", "模板列以外", "员工姓名", "前导零"], strict=True):
            self.assertEqual(row["status"], "ERROR")
            self.assertIn(message, row["messages"][0])
        invalid_files = (
            self._inputs(self._row("one"), title="错误工作表"),
            self._inputs(self._row("one"), columns=(*ROSTER_IMPORT_COLUMNS, "other")),
            self._inputs(),
            self._inputs(self._row("one"), key="使用文件名不能当作稳定标识.xlsx"),
            self._inputs(*[self._row(str(index)) for index in range(MAX_ROWS + 1)]),
        )
        for invalid in invalid_files:
            self.assertTrue(preflight_roster_import(**invalid)["file_error"])
        self.assertFalse(Employee.objects.exists())

    def test_file_structure_error_stops_before_row_matching_and_commit(self):
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("private/record", b"")
            archive.writestr("PRIVATE/record", b"")
        inputs = {"source_record_key": "", "workbook_data": b64encode(data.getvalue()).decode()}
        for report in (preflight_roster_import(**inputs), commit_roster_import(**inputs, preview_token="stale")):
            self.assertIn("同名文件或目录", report["file_error"])
            self.assertNotIn("private", report["file_error"].lower())
            self.assertFalse(report["ok"])
            self.assertFalse(report["committed"])
            self.assertIsNone(report["preview_token"])
            self.assertEqual(report["rows"], [])
        self.assertFalse(Employee.objects.exists())
        self.assertFalse(RosterImportSource.objects.exists())

    def test_chinese_labels_and_old_codes_refer_to_the_same_hire(self):
        """四种用工类型按同一稳定编码登记，旧表重送沿用原任用，错列表头整批拒绝。"""
        chinese = ("原人员行标识", "姓名", "部门编码", "岗位编码", "用工类型", "入职日期")
        labels = ("正式员工", "试用期", "实习生", "兼职")
        codes = ("REGULAR", "PROBATION", "INTERN", "PART_TIME")
        rows = [self._row(code, employment_type_code=label) for code, label in zip(codes, labels, strict=True)]
        current = self._inputs(*rows, columns=chinese)
        saved = self._submit(current)
        self.assertTrue(saved["committed"], saved)
        self.assertEqual(list(Assignment.objects.order_by("pk").values_list("employment_type_code", flat=True)), list(codes))
        legacy = self._inputs(*(self._row(code, employment_type_code=code.lower()) for code in codes))
        self.assertFalse(commit_roster_import(**legacy, preview_token=saved["preview_token"])["committed"])
        replay = self._submit(legacy)
        self.assertEqual([row["status"] for row in replay["rows"]], ["REUSE"] * 4)
        self.assertEqual([row["employee_no"] for row in replay["rows"]], [row["employee_no"] for row in saved["rows"]])
        for columns in ((chinese[0], *ROSTER_IMPORT_COLUMNS[1:]), (*chinese[:2], chinese[3], chinese[2], *chinese[4:])):
            invalid = preflight_roster_import(**self._inputs(*rows, columns=columns))
            self.assertIn("表头", invalid["file_error"])
        self.assertEqual(Employment.objects.count(), 4)

    def test_commit_revalidates_catalog_and_rolls_back_employee_assignment_and_number_on_late_error(self):
        inputs = self._inputs(self._row("first"), self._row("second", department_code="SUP", position_code="CONTROL"))
        preview = preflight_roster_import(**inputs)
        self.assertTrue(preview["ok"], preview)
        token = preview["preview_token"]
        self.assertTrue(commit_roster_import(**{**inputs, "source_record_key": "other-ledger"}, preview_token=token)["file_error"])
        changed = self._inputs(self._row("different"))
        self.assertIn("重新预检", commit_roster_import(**changed, preview_token=token)["file_error"])

        def register(result, facts, assignment, digest, *, source_key, actor_id):
            if result["source_line_key"] == "SECOND":
                raise ValidationError("并发更新导致登记失败。")
            return _register_hire(result, facts, assignment, digest, source_key=source_key, actor_id=actor_id)

        with patch("apps.hr.services.roster_import._register_hire", side_effect=register):
            failed = commit_roster_import(**inputs, preview_token=token)
        self.assertFalse(failed["committed"])
        self.assertEqual(failed["rows"][1]["messages"], ["并发更新导致登记失败。"])
        self.assertTrue(all("employee_id" not in row for row in failed["rows"]))
        self.assertFalse(Employee.objects.exists())
        self.assertFalse(Employment.objects.exists())
        self.assertFalse(Assignment.objects.exists())
        self.assertFalse(RosterImportSource.objects.exists())
        self.position.refresh_from_db()
        self.assertEqual(self.position.last_employee_sequence, 0)

        Position.objects.filter(pk=self.other_position.pk).update(is_active=False)
        stale = commit_roster_import(**inputs, preview_token=token)
        self.assertFalse(stale["committed"])
        self.assertIn("启用的岗位", stale["rows"][1]["messages"][0])
        self.assertFalse(Employee.objects.exists())

    @override_settings(ROOT_URLCONF="apps.pm.tests.roster_import_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_isolated_http_generated_xlsx_template_preflight_and_atomic_commit(self):
        path = "/api/preview/roster/import/"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            template = self.client.get(path + "template/")
            self.assertEqual(template.status_code, 200)
            self.assertEqual(template["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.assertIn("mboss-roster-v1.xlsx", template["Content-Disposition"])
            self.assertIn("no-store", template["Cache-Control"])
            workbook = load_workbook(BytesIO(template.content))
            sheet = workbook[ROSTER_IMPORT_SHEET]
            self.assertEqual(tuple(cell.value for cell in sheet[1]), ROSTER_IMPORT_COLUMNS)
            sheet.append(self._row("first"))
            output = BytesIO()
            workbook.save(output)
            workbook.close()
            inputs = {"source_record_key": "ledger", "workbook_data": b64encode(output.getvalue()).decode()}
            preview = self.client.post(path + "preflight/", inputs, content_type="application/json")
            self.assertEqual(preview.status_code, 200)
            self.assertIn("no-store", preview["Cache-Control"])
            self.assertTrue(preview.json()["ok"], preview.json())
            self.assertFalse(Employee.objects.exists())
            self.assertEqual(self.client.post(path + "commit/", inputs, content_type="application/json").status_code, 400)
            payload = {**inputs, "preview_token": preview.json()["preview_token"]}
            committed = self.client.post(path + "commit/", payload, content_type="application/json")
            self.assertTrue(committed.json()["committed"], committed.json())
            self.assertEqual(committed.json()["rows"][0]["employee_no"], "jgdrtmyl20261103")
            self.assertIn("no-store", committed["Cache-Control"])
            self.assertEqual(self.client.get(path + "template/", REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_isolated"):
            self.assertEqual(self.client.post(path + "preflight/", inputs, content_type="application/json").status_code, 404)
