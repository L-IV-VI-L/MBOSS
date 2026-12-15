"""从工作台经办入口实测工资与两个项目月成本，核对本人范围、金额字段及撤权。"""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.tests.processing_fixtures import MONTH, create_employee, create_projects
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, leave_employment, rehire_employee, transfer_assignment
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog




@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProcessingWorkbenchTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("processing_root", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.root.username).status_code, 200)
        self.dept = Department.objects.create(name="经营部", code="P1")
        self.other = Department.objects.create(name="其他部", code="P2")
        self.user = User.objects.create_user("processing_reader", PASSWORD, department=self.dept, must_change_password=False)
        self.job, self.assignment, self.social = create_employee("A", self.dept)

    def post(self, url, data=None, expected=204):
        response = submit(self.client, url, data or {})
        self.assertEqual(response.status_code, expected, response.content)
        return response

    def rows(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def test_payroll_performance_picker_requires_source_grant_and_returns_confirmed_month(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
        from apps.hr.services.special_events import confirm_special_event, record_special_event

        other_job, other_assignment, _ = create_employee("PICK_OTHER", self.other)
        def performance(job, month, key, confirmed):
            event = confirm_special_event(record_special_event(
                period_month=month, occurred_on=month, source_system_code="MANUAL",
                source_version_key="v1", source_record_key=key, source_reference="绩效选择验收",
                beneficiary_employment_id=job.pk, event_type_code="MANUAL", manual_amount="12.34",
            ).pk)
            result = calculate_performance_result(special_event_id=event.pk)
            return confirm_performance_result(result.pk) if confirmed else result

        selected = performance(self.job, MONTH, "PAY-PICK-CURRENT", True)
        performance(self.job, MONTH, "PAY-PICK-DRAFT", False)
        performance(other_job, MONTH, "PAY-PICK-OTHER", True)
        path = "/api/hr/payroll-runs/performance-choices/"
        query = {"assignment_id": self.assignment.pk, "period_month": "2026-11"}
        response = self.client.get(path, query)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([(r["result_id"], r["original_amount"]) for r in response.json()["results"]],
                         [(selected.pk, "12.34")])
        self.post("/api/hr/payroll-runs/", {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat(),
                                          "performance_ids": [selected.pk]})
        row, = self.rows("/api/hr/payroll-runs/")
        revision = self.client.get(f"/api/hr/payroll-runs/{row['id']}/performance-choices/")
        self.assertEqual(revision.status_code, 200, revision.content)
        self.assertEqual([item["result_id"] for item in revision.json()["results"]], [selected.pk])
        operator = create_operator(admin=self.root, catalog=self.catalog, username="picker_own_only", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), rights={
                "hr.employee":"view", "hr.payroll_run":"view create", "hr.performance_adjustment":"view",
            }, menus=())
        sign_in(self.client, operator.username)
        self.assertEqual(self.client.get(path, query).status_code, 200)
        self.assertEqual(self.client.get(path, {**query, "assignment_id":other_assignment.pk}).status_code, 403)
        no_source = create_operator(admin=self.root, catalog=self.catalog, username="picker_payroll_only", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), rights={
                "hr.employee":"view", "hr.payroll_run":"view create",
            }, menus=())
        sign_in(self.client, no_source.username)
        self.assertEqual(self.client.get(path, query).status_code, 403)

    def test_withdraw_wage_draft_preserves_confirmed_version(self):
        """更正草稿可以撤销；可采用版本始终指向已确认的原单。"""
        url = "/api/hr/wage-entries/"
        item = {"entry_kind": "REWARD", "entry_amount": "35.00", "reason": "项目奖励"}
        source = dict(item, assignment_id=self.assignment.pk, period_month=MONTH.isoformat(), source_record_key="HR-42")
        self.post(url, source)
        first, = self.rows(url)
        self.assertIn("void_draft", first["actions"])
        original = f"{url}{first['id']}/"
        self.post(original+"confirm/")
        self.post(original+"void_draft/", {"reason": "误录"}, expected=400)
        self.post(original+"revise/", dict(item, entry_amount="12.10"))
        latest = next(row for row in self.rows(url) if row["supersedes_id"] == first["id"])
        path = f"{url}{latest['id']}/"
        self.post(path+"void_draft/", {"reason": "  "}, expected=400)
        self.post(path+"void_draft/", {"reason": "新金额有误"})
        self.post(path+"confirm/", expected=400)
        self.assertEqual(next(row for row in self.rows(url) if row["id"] == latest["id"])["status_code"], "VOID")
        query = {"assignment_id": self.assignment.pk, "period_month": "2026-11"}
        choices = self.client.get(url+"choices/", query).json()["results"]
        self.assertEqual([row["id"] for row in choices], [first["id"]])
        self.post(path+"revise/", dict(item, entry_amount="13.10"))
        self.assertEqual(len(self.rows(url)), 3)

    def test_wage_entry_version_adoption_and_original(self):
        url = "/api/hr/wage-entries/"
        run_url = "/api/hr/payroll-runs/"
        source = {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat(), "entry_kind": "PENALTY",
                  "entry_amount": "30.15", "reason": "核对考勤扣罚", "source_record_key": "HR-NOV-L3"}
        self.post(url, source)
        self.post(url, source)
        original, = self.rows(url)
        self.assertEqual(original["entry_amount"], "-30.15")
        self.post(url, {**source, "entry_amount": "31.00"}, expected=400)
        query = {"assignment_id": self.assignment.pk, "period_month": "2026-11"}
        choices = lambda: self.client.get(url+"choices/", query).json()["results"]
        self.assertEqual(choices(), [])
        trial = {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat()}
        self.post(run_url, {**trial, "adjustment_ids": [original["id"]]}, expected=400)
        detail = f"{url}{original['id']}/"
        self.post(detail+"confirm/")
        change = {"entry_kind": "OTHER_PENALTY", "entry_amount": "10.03", "reason": "原单核实为十元零三分"}
        self.post(detail+"revise/", change)
        self.post(detail+"revise/", change)
        self.assertEqual([r["id"] for r in choices()], [original["id"]])
        current = next(r for r in self.rows(url) if r["supersedes_id"] == original["id"])
        self.assertEqual(current["entry_kind"], "OTHER_PENALTY")
        self.post(f"{url}{current['id']}/confirm/")
        self.assertEqual([r["id"] for r in choices()], [current["id"]])
        self.post(run_url, {**trial, "adjustment_ids": [original["id"]]}, expected=400)
        self.post(run_url, {**trial, "adjustment_ids": [current["id"]]})
        row, = self.rows(run_url)
        self.assertEqual(row["gross_amount"], "989.97")
        run = f"{run_url}{row['id']}/"
        self.post(run+"confirm_gross/")
        self.assertEqual(choices(), [])
        self.assertEqual(next(r for r in self.rows(url) if r["id"] == current["id"])["actions"], [])
        self.post(url, source)  # 原单重送不会改动已确认应发。
        self.post(f"{url}{current['id']}/revise/", change, expected=400)
        self.post(url, {**source, "source_record_key": "LATE"}, expected=400)
        self.post(run+"register_tax/", {"source_record_key": "TAX-WAGE", "tax_amount": "0"})
        row, = self.rows(run_url)
        self.post(run+"confirm_net/", {"tax_input_id": row["tax_input_id"], "social_input_id": self.social.pk})
        line, = [line for line in self.client.get(f"/api/hr/payroll/{row['id']}/").json()["payroll_lines"]
                 if line["adjustment_id"]]
        self.assertEqual((line["amount"], line["wage_entry_reference"], line["wage_entry_reason"]),
                         ("-10.03", source["source_record_key"], change["reason"]))

    def test_wage_entry_selects_historical_payroll_assignment(self):
        # 月中调岗后仍选工资开始日的任职，下月才采用新任职。
        new = transfer_assignment(employment_id=self.job.pk, effective_on=date(2026, 11, 12), change_reason="调岗",
            assignment=AssignmentDetails(self.other.pk, "运营", Assignment.EmploymentType.REGULAR))
        path = "/api/hr/wage-entries/assignments/"
        for month, expected in (("2026-11", self.assignment.pk), ("2026-12", new.pk)):
            result = self.client.get(path, {"period_month": month})
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual([row["id"] for row in result.json()["results"]], [expected])
        self.post("/api/hr/wage-entries/", {"assignment_id": new.pk, "period_month": MONTH.isoformat(),
            "entry_kind": "REWARD", "entry_amount": "1", "source_record_key": "WRONG-JOB", "reason": "月份不符"}, expected=403)

    def test_trial_period_lists_distinct_employments_and_rechecks_chosen_assignment(self):
        """月中调岗仍用起薪日岗位，同月再入职使用单独工号和出勤。"""
        runs = "/api/hr/payroll-runs/"
        choices = runs + "assignments/"
        new = transfer_assignment(employment_id=self.job.pk, effective_on=date(2026, 11, 10), change_reason="换岗",
            assignment=AssignmentDetails(self.other.pk, "运营", Assignment.EmploymentType.REGULAR))
        leave_employment(employment_id=self.job.pk, left_on=date(2026, 11, 12))
        hired = rehire_employee(employee_id=self.job.employee_id, employee_no="A-NEW", hired_on=date(2026, 11, 20),
            assignment=AssignmentDetails(self.other.pk, "主管", Assignment.EmploymentType.REGULAR))
        current = hired.assignments.get()
        for month, expected in (("2026-10", []), ("2026-11", [self.assignment.pk, current.pk]), ("2026-12", [current.pk])):
            self.assertEqual([row["id"] for row in self.rows(choices + "?period_month=" + month)], expected)
        second = self.client.get(choices, {"period_month":"2026-11", "page_size":1, "page":2})
        self.assertEqual((second.json()["count"], second.json()["results"][0]["employee_no"]), (2, "A-NEW"))
        self.assertIn("no-store", second["Cache-Control"])
        self.assertEqual(self.client.get(choices, {"period_month":"2026-13"}).status_code, 400)
        self.assertEqual(self.client.get(choices + "?period_month=2026-10&period_month=2026-11").status_code, 400)
        trial = {"period_month":MONTH.isoformat(), "assignment_id":new.pk}
        self.post(runs, trial, expected=400)
        self.post(runs, {**trial, "assignment_id":current.pk}, expected=400)  # 新任用尚无确认出勤。
        self.post(runs, {**trial, "assignment_id":self.assignment.pk})
        result, = self.rows(runs)
        self.assertEqual((result["department_name"], result["gross_amount"]), (self.dept.name, "1000.00"))

        # 新工号补齐自己的标准和出勤后，两段工资并存，各自采用本次任用的数据。
        from apps.hr.services.payroll_inputs import confirm_wage_standard, record_wage_standard
        confirm_wage_standard(record_wage_standard(employee_id=hired.employee_id, employment_id=hired.pk,
            valid_from=hired.hired_on, source_system_code="MANUAL", source_record_key="REHIRE-NOV", source_version_key="1",
            items=[{"item_code":"BASIC", "item_name_snapshot":"基本工资", "amount":"900", "attendance_policy_code":"PRORATE"}]).pk)
        attendance = "/api/hr/attendance-months/"
        self.post(attendance, {**trial, "assignment_id":current.pk, "unit_code":"DAY", "required_units":"8",
                               "credited_units":"4", "source_reference":"再入职核签表"})
        new_attendance = next(row for row in self.rows(attendance) if row["source_reference"] == "再入职核签表")
        self.post(f"{attendance}{new_attendance['id']}/confirm/")
        self.post(runs, {**trial, "assignment_id":current.pk})
        self.assertCountEqual([(row["assignment_id"], row["attendance_id"], row["gross_amount"])
                               for row in self.rows(runs)], [
            (self.assignment.pk, result["attendance_id"], "1000.00"), (current.pk, new_attendance["id"], "450.00")])

    def test_trial_replay_after_backdated_transfer_checks_original_assignment(self):
        """同部门追溯调岗后重送工资试算，也不能将旧任职的工资当成新任职的结果。"""
        job, original, _ = create_employee("RETRO", self.dept, hired_on=date(2026, 10, 1))
        runs = "/api/hr/payroll-runs/"
        data = {"period_month":MONTH.isoformat(), "assignment_id":original.pk}
        self.post(runs, data)
        moved = transfer_assignment(employment_id=job.pk, effective_on=MONTH, change_reason="补登月初岗位调整",
            assignment=AssignmentDetails(self.dept.pk, "运营", Assignment.EmploymentType.REGULAR))
        self.assertIn(moved.pk, [r["id"] for r in self.rows(runs+"assignments/?period_month=2026-11")])
        self.post(runs, data, expected=400)
        self.post(runs, {**data, "assignment_id":moved.pk}, expected=400)
        row, = self.rows(runs)
        self.assertEqual((row["assignment_id"], row["gross_amount"]), (original.pk, "1000.00"))

    def test_trial_choices_require_source_dates_and_target_writable_fields(self):
        """跨部门可见花名册并不扩大工资办理范围，候选总数只计算能办的任职。"""
        create_employee("OTHER", self.other)
        url = "/api/hr/payroll-runs/assignments/?period_month=2026-11"
        self.role("trial_fields", (GrantRule("hr.payroll_run.action.create", "CUSTOM", (self.dept.pk,), tuple(
            FieldRule("hr.payroll_run.field."+key, can_write=True) for key in ("assignment_id", "period_month"))),
            GrantRule("hr.employee.action.view", "ALL")), protected=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.role("trial_partial", (GrantRule("hr.payroll_run.action.create", "CUSTOM", (self.other.pk,),
            (FieldRule("hr.payroll_run.field.period_month", can_write=True),)),), protected=True)
        self.role("trial_dates", (GrantRule("hr.employee.action.view", "ALL", fields=tuple(
            FieldRule("hr.employee.field."+key, "PLAIN") for key in ("hired_on", "left_on", "effective_on"))),),
            protected=True)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        row, = response.json()["results"]
        self.assertEqual((response.json()["count"], row["id"]), (1, self.assignment.pk))
        self.assertNotIn("full_name", row)
        self.assertEqual(self.client.get("/api/hr/wage-entries/assignments/?period_month=2026-11").status_code, 403)

    def test_wage_entry_limits_and_source_read_access(self):
        url = "/api/hr/wage-entries/"
        data = {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat(), "entry_kind": "REWARD",
                "entry_amount": "20.31", "reason": "考评奖励", "source_record_key": "SHARED"}
        for value in ("0", "-12", "0.001"):
            self.post(url, {**data, "entry_amount": value}, expected=400)
        self.post(url, {**data, "entry_kind": "CORRECTION"}, expected=400)
        self.post(url, data)
        _, other_job, _ = create_employee("WAGE-OTHER", self.other)
        self.post(url, {**data, "assignment_id": other_job.pk})
        entries = self.rows(url)
        for entry in entries:
            self.post(f"{url}{entry['id']}/confirm/")
        self.role("wage_entry_masked", (GrantRule("hr.wage_entry.action.view", "CUSTOM", (self.dept.pk,),
            (FieldRule("hr.wage_entry.field.entry_amount", "MASKED"),)),))
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        with patch("apps.hr.wage_entry_api.payroll_adjustment_amount", side_effect=AssertionError("受限金额不应解密")):
            row, = self.rows(url)
        self.assertEqual(row["entry_amount"], "***")
        self.assertNotIn("reason", row)
        self.post(f"{url}{row['id']}/confirm/", expected=403)
        self.assertEqual(self.client.get(url+"choices/", {"assignment_id": self.assignment.pk,
                                                         "period_month": "2026-11"}).status_code, 403)
        # 即使知道原单编号且可试算工资，也不能采用无原单明文查看权的新来源。
        grants = (GrantRule("hr.employee.action.view", "CUSTOM", (self.dept.pk,)),
                  GrantRule("hr.payroll_run.action.create", "CUSTOM", (self.dept.pk,), tuple(
                      FieldRule("hr.payroll_run.field."+k, can_write=True) for k in ("assignment_id", "period_month", "adjustment_ids"))))
        self.role("limited_wage_trial", grants, protected=True)
        for entry_id in (row["id"], next(r["id"] for r in entries if r["id"] != row["id"]), 999999):
            self.post("/api/hr/payroll-runs/", {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat(),
                                               "adjustment_ids": [entry_id]}, expected=403)

    def test_payroll_uses_confirmed_attendance_from_workbench(self):
        """应出勤先登记，待实际数确认后按 18/20 折算，工资保存采用版本。"""
        _, assignment, _ = create_employee("ATTEND-B", self.dept, with_attendance=False)
        attendance = "/api/hr/attendance-months/"
        runs = "/api/hr/payroll-runs/"
        run_fields = {"period_month": MONTH.isoformat(), "assignment_id": assignment.pk}
        self.post(attendance, {**run_fields, "required_units": "20", "unit_code": "DAY",
                              "source_reference": "B 员工月度应出勤表"})
        first, = [r for r in self.rows(attendance) if r["source_reference"] == "B 员工月度应出勤表"]
        self.post(runs, run_fields, expected=400)
        self.post(f"{attendance}{first['id']}/revise/", {
            "required_units": "20", "credited_units": "18", "unit_code": "DAY",
            "source_reference": "B 员工核签实到表", "adjustment_reason": "月末补入实到天数",
        })
        second, = [r for r in self.rows(attendance) if r["supersedes_id"] == first["id"]]
        self.post(f"{attendance}{second['id']}/confirm/")
        self.post(runs, run_fields)
        calculated, = self.rows(runs)
        self.assertEqual(calculated["attendance_id"], second["id"])
        document, = self.client.get(f"{runs}{calculated['id']}/sources/attendance_id/").json()["documents"]
        self.assertEqual(document["fields"]["revision_no"], second["revision_no"])
        self.assertEqual(document["fields"]["source_reference"], "B 员工核签实到表")
        self.assertEqual(calculated["gross_amount"], "900.00")

    def payroll(self, job, assignment, social):
        url = "/api/hr/payroll-runs/"
        args = {"assignment_id":assignment.pk, "period_month":MONTH.isoformat()}
        self.post(url, args)
        self.post(url, args)
        row, = [row for row in self.rows(url) if row["assignment_id"] == assignment.pk]
        self.assertEqual(row["gross_amount"], "1000.00")
        self.assertIsNotNone(row["attendance_id"])
        self.assertIn("v1", row["wage_sources"])
        detail = f"{url}{row['id']}/"
        self.post(detail + "confirm_gross/")
        self.post(detail + "register_tax/", {"source_record_key":f"TAX-{job.pk}", "tax_amount":"20"})
        row = next(r for r in self.rows(url) if r["id"] == row["id"])
        args = {"social_input_id":social.pk, "tax_input_id":row["tax_input_id"]}
        self.post(detail + "confirm_net/", args)
        self.post(detail + "confirm_net/", args)
        net = next(r for r in self.rows("/api/hr/payroll/") if r["id"] == row["id"])
        self.assertEqual(net["net_amount"], "880.00")
        return row["id"]

    def role(self, name, rules, protected=False):
        role = create_role(actor=self.root, catalog=self.catalog, code=name, name=name, protected=protected)
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.user.pk)
        return role

    def test_finance_tax_zero_missing_and_adopted_version(self):
        """工资未收到税额时不能确认实发。明确的零可以采用，晚到税额留在自己的版本。"""
        from apps.hr.payroll_models import PayrollRecord, TaxInput
        from apps.hr.services.payroll import FeedbackSource, record_tax_feedback

        url = "/api/hr/payroll-runs/"
        self.post(url, {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat()})
        row, = self.rows(url)
        detail = f"{url}{row['id']}/"
        feedback = {"source_record_key": "TAX-ZERO", "tax_amount": "0"}
        self.post(detail + "register_tax/", feedback, expected=400)
        self.post(detail + "confirm_gross/")
        self.assertIsNone(self.rows(url)[0]["tax_amount"])
        self.post(detail + "confirm_net/", {"social_input_id": self.social.pk, "tax_input_id": 99999}, expected=400)

        self.post(detail + "register_tax/", feedback)
        self.post(detail + "register_tax/", feedback)
        self.post(detail + "register_tax/", {**feedback, "tax_amount": "15"}, expected=400)
        original, = TaxInput.objects.filter(payroll_record_id=row["id"])
        self.assertEqual(self.rows(url)[0]["tax_amount"], "0.00")
        self.post(detail + "confirm_net/", {"social_input_id": self.social.pk, "tax_input_id": original.pk})
        payroll = PayrollRecord.objects.get(pk=row["id"])
        record_tax_feedback(payroll_id=payroll.pk, gross_fingerprint=payroll.gross_fingerprint, tax_amount="15",
                            source=FeedbackSource("FINANCE", "TAX-ZERO", "2"), supersedes_id=original.pk,
                            correction_reason="财务补发更正回执")
        archived, = self.rows(url)
        self.assertEqual((archived["tax_input_id"], archived["tax_amount"], archived["net_amount"]),
                         (original.pk, "0.00", "900.00"))

        # 只有读取工资的权限，并不自动获得财务回填税额的明文。
        role = self.role("taxmasked", (GrantRule("hr.payroll_run.action.view", "CUSTOM", (self.dept.pk,),
                          (FieldRule("hr.payroll_run.field.tax_amount", "MASKED"),)),))
        sign_in(self.client, self.user.username)
        with patch("apps.hr.processing_api.tax_feedback_amount", side_effect=AssertionError("未获个税明文权限")):
            self.assertEqual(self.rows(url)[0]["tax_amount"], "***")
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk,
                                   grants=(GrantRule("hr.payroll_run.action.view", "CUSTOM", (self.dept.pk,)),))
            self.assertNotIn("tax_amount", self.rows(url)[0])

    def test_payslip_wage_source_permissions_and_frozen_version(self):
        result_id = self.payroll(self.job, self.assignment, self.social)
        url = f"/api/hr/payroll/{result_id}/"
        original, = self.client.get(url).json()["adopted_wages"]
        self.assertEqual(original["attendance"]["unit"], "日")
        self.assertEqual(original["start"], "2026-11-01")
        # 确认的新工资标准可用于后续核算，旧工资仍回查采用的 1000 元原标准。
        from apps.hr.services.payroll_inputs import confirm_wage_standard, record_wage_standard
        confirm_wage_standard(record_wage_standard(employee_id=self.job.employee_id, employment_id=self.job.pk,
            valid_from=MONTH, source_system_code="MANUAL", source_record_key="WAGE-A", source_version_key="2",
            supersedes_id=original["source_id"], change_reason="复核个人标准",
            items=[{"item_code":"BASIC","item_name_snapshot":"基本工资","attendance_policy_code":"PRORATE","amount":"1500"}]).pk)
        self.assertEqual(self.client.get(url).json()["adopted_wages"], [original])
        pay = GrantRule("hr.payroll.action.view", "DEPT", fields=tuple(
            FieldRule("hr.payroll.field."+key, "PLAIN") for key in ("employee_no","period_month","payroll_lines")))
        roster = GrantRule("hr.employee.action.view", "DEPT", fields=(FieldRule("hr.employee.field.employee_id","PLAIN"),))
        wage = GrantRule("hr.wage_standard.action.view","DEPT", fields=(FieldRule("hr.wage_standard.field.standard","PLAIN"),))
        role = self.role("wage-source-reader", (pay,roster,wage), protected=True)
        sign_in(self.client,self.user.username)
        narrow, = self.client.get(url).json()["adopted_wages"]
        self.assertEqual(narrow["items"], original["items"])
        self.assertNotIn("attendance",narrow)
        self.assertIsNone(narrow["start"])
        for rules in ((pay,roster), (pay,wage), (roster,wage,GrantRule("hr.payroll.action.view","DEPT"))):
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
            with patch("apps.hr.wage_api.get_wage_standard_item_amount") as decrypt:
                self.assertNotIn("adopted_wages",self.client.get(url).json())
                decrypt.assert_not_called()

    def test_wage_origin_remains_scoped_after_employee_moves_into_department(self):
        from apps.hr.services.attendance import AttendanceSource, record_attendance_month
        from apps.hr.services.employment import hire_employee
        from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
        october = date(2026,10,1)
        job = hire_employee(full_name="调入员工", employee_no="TR-WAGE", hired_on=october,
                            assignment=AssignmentDetails(self.other.pk,"专员","REGULAR"))
        confirm_wage_standard(record_wage_standard(employee_id=job.employee_id, employment_id=job.pk,
            valid_from=october, items=[{"item_code":"BASIC","item_name_snapshot":"基本工资",
                "attendance_policy_code":"PRORATE","amount":"1000"}],
            source_system_code="MANUAL",source_record_key="TR-WAGE",source_version_key="1").pk)
        transfer_assignment(employment_id=job.pk,effective_on=MONTH,assignment=AssignmentDetails(self.dept.pk,"运营","REGULAR"))
        assignment = job.assignments.get(valid_from=MONTH)
        record_attendance_month(employee_id=job.employee_id,employment_id=job.pk,period_month=MONTH,unit_code="DAY",
            required_units="20",credited_units="20",source=AttendanceSource("MANUAL","TR-ATT","1"),confirm=True)
        social = confirm_social_input(record_social_input(employee_id=job.employee_id,period_month=MONTH,
            personal_amount="100",employer_amount="200",source_system_code="MANUAL",source_record_key="TR-SOC",
            source_version_key="1",source_reference="调入样本实际社保账单").pk)
        result_id = self.payroll(job,assignment,social)
        url = f"/api/hr/payroll/{result_id}/"
        self.assertIn("adopted_wages",self.client.get(url).json())
        pay = GrantRule("hr.payroll.action.view","DEPT",fields=tuple(FieldRule("hr.payroll.field."+key,"PLAIN")
                        for key in ("employee_no","period_month","payroll_lines")))
        roster = GrantRule("hr.employee.action.view","DEPT",fields=(FieldRule("hr.employee.field.employee_id","PLAIN"),))
        wage = GrantRule("hr.wage_standard.action.view","DEPT",fields=(FieldRule("hr.wage_standard.field.standard","PLAIN"),))
        self.role("origin-restricted",(pay,roster,wage),protected=True)
        sign_in(self.client,self.user.username)
        with patch("apps.hr.wage_api.get_wage_standard_item_amount") as decrypt:
            detail = self.client.get(url).json()
            self.assertEqual(detail["payroll_lines"][0]["amount"],"1000.00")
            self.assertNotIn("adopted_wages",detail)
            decrypt.assert_not_called()

    def test_adopted_social_bill_requires_pay_and_source_access(self):
        result_id = self.payroll(self.job, self.assignment, self.social)
        url = f"/api/hr/payroll/{result_id}/"
        def salary_rule(state, number="PLAIN"):
            return GrantRule("hr.payroll.action.view", "DEPT", fields=(
                FieldRule("hr.payroll.field.personal_social_amount", state),
                FieldRule("hr.payroll.field.employee_no", number),
                FieldRule("hr.payroll.field.period_month", "PLAIN")))
        roster = GrantRule("hr.employee.action.view", "DEPT", fields=(
            FieldRule("hr.employee.field.employee_id","PLAIN"),))
        social = GrantRule("hr.social_bill.action.view", "DEPT", fields=(
            FieldRule("hr.social_bill.field.bill", "PLAIN"),))
        role = self.role("social-source-reader", (salary_rule("PLAIN"), roster, social), protected=True)
        sign_in(self.client, self.user.username)
        def read():
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()
        # 旧来源只有合计，没有基数和险种金额；不得把缺项补为零。
        source = read()["adopted_social_bill"]
        self.assertEqual((source["id"],source["personal"],source["employer"],source["items"],source["contribution_base"]),
                         (self.social.pk,"100.00","200.00",[],None))
        for rules in ((salary_rule("MASKED"), roster, social), (salary_rule("PLAIN"), roster),
                      (salary_rule("PLAIN"), social), (salary_rule("PLAIN","MASKED"), roster, social),
                      (salary_rule("PLAIN"),GrantRule("hr.employee.action.view","DEPT"),social)):
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=rules)
            with patch("apps.hr.services.social_entry.get_social_input_amounts") as decrypt:
                self.assertNotIn("adopted_social_bill",read())
                decrypt.assert_not_called()
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk,
                               grants=(salary_rule("PLAIN"), roster, social))
        # 工资归属和当前任职都仍可见，但本月中途转往另一部门。
        for day, department in ((date(2026,11,5),self.other),(date(2026,11,10),self.dept)):
            transfer_assignment(employment_id=self.job.pk,effective_on=day,
                                assignment=AssignmentDetails(department.pk,"运营","REGULAR"))
        detail = read()
        self.assertEqual(detail["personal_social_amount"],"100.00")
        self.assertNotIn("adopted_social_bill",detail)

    def test_30_70_workbench_pipeline_and_department_projection(self):
        projects = create_projects(self.job, self.dept, self.other)
        payroll = self.payroll(self.job, self.assignment, self.social)
        costs, shares = "/api/hr/employee-costs/", "/api/pm/labor-shares/"
        self.post(costs, {"payroll_record_ids":[payroll], "social_input_id":self.social.pk})
        cost, = self.rows(costs)
        self.assertEqual(Decimal(cost["cost_amount"]), Decimal("1200"))
        self.post(f"{costs}{cost['id']}/confirm_cost/")
        preview = self.post(shares+"live-review/", {"cost_id":cost["id"]}, 200)
        self.assertIn("no-store", preview.headers["Cache-Control"])
        report = preview.json()
        self.assertEqual([(Decimal(p["seconds"])/3600, p["amount"]) for p in report["projects"]],
                         [(30, "360.00"), (70, "840.00")])
        self.assertEqual(self.rows(shares), [])
        checked = {"cost_id":cost["id"], "basis":report["basis"], "prior_batch_id":None}
        self.post(shares+"live-confirm/", checked)
        for _ in range(2):
            self.post(shares, {"cost_id":cost["id"]})
        rows = self.rows(shares)
        self.assertEqual([(r["project_id"], Decimal(r["allocated_amount"])) for r in rows],
                         [(projects[0].pk, Decimal("360")), (projects[1].pk, Decimal("840"))])
        self.assertTrue(all(r["payroll_versions"] == f"#{payroll} v1" and
                            r["social_versions"] == f"#{self.social.pk} v1" for r in rows))
        create_fields = (FieldRule("pm.labor_share.field.cost_id", "HIDDEN", True),)
        self.role("project-reader", (
            GrantRule("pm.labor_share.action.view", "DEPT", fields=(FieldRule("pm.labor_share.field.allocated_amount", "MASKED"),)),
            GrantRule("pm.labor_share.action.create", "DEPT", fields=create_fields),
            GrantRule("pm.project.action.view", "ALL"), GrantRule("hr.employee_cost.action.view", "ALL"),
        ), protected=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.assertEqual(self.rows(shares), [{"id":rows[0]["id"], "allocated_amount":"***"}])
        self.post(shares+"live-review/", {"cost_id":cost["id"]}, 403)
        self.post(shares+"live-confirm/", checked, 403)
        self.post(shares, {"cost_id":cost["id"]}, 403)
        self.assertEqual(self.client.get(costs).json()["results"], [{"id":cost["id"], "actions":[], "action_fields":{}}])

        # 成本、项目名称和时长均可见，但分摊行名称隐藏或只有其中一个部门时，均不可预览整月。
        from apps.core.tests.workbench_role_fixtures import create_operator
        fields = {"project_id","allocated_amount","numerator","denominator","method_code","personnel_group_code",
                  "allocation_batch_id","revision_no","project_name"}
        for label, departments, readable in (("hidden", (self.dept.pk,self.other.pk), fields-{"project_name"}),
                                             ("partial", (self.dept.pk,), fields)):
            actor = create_operator(admin=self.root, catalog=self.catalog, username="host_"+label, password=PASSWORD,
                department=self.dept, department_ids=departments, menus=("pm.labor_share",),
                rights={"hr.employee_cost":"view","pm.project":"view","pm.labor_share":"view create"},
                read_fields={"pm.labor_share":readable, "hr.employee_cost":{"cost_amount","period_month","status_code"},
                             "pm.project":{"name"}})
            sign_in(self.client,actor.username)
            self.post(shares+"live-review/", {"cost_id":cost["id"]},403)
            self.post(shares+"live-confirm/", checked,403)
        # 新增确认的工作日改变两项目的分母；原份额仅可作为冻结历史。
        from datetime import datetime, timedelta
        from apps.hr.tests.processing_fixtures import ZONE
        from apps.pm.models import ProjectMember
        from apps.pm.services.operations import confirm_live_participant, confirm_live_session, record_live_participant, record_live_session
        sign_in(self.client, self.root.username)
        member = ProjectMember.objects.get(project=projects[0],employee=self.job.employee)
        start = datetime(2026,11,13,8,tzinfo=ZONE)
        end = start + timedelta(hours=10)
        session = confirm_live_session(record_live_session(project_room_id=member.project_room_id,session_key="ADDED-DAY",
            actual_start_at=start,actual_end_at=end,business_date=start.date()).pk)
        confirm_live_participant(record_live_participant(session_id=session.pk,member_id=member.pk,
            employee_id=self.job.employee_id,role_code="HOST",joined_at=start,left_at=end).pk)
        self.assertTrue(all(r["needs_review"] for r in self.rows(shares)))
        self.post(shares+"live-confirm/", checked, 400)
        self.post(shares,{"cost_id":cost["id"],"prior_batch_id":rows[0]["allocation_batch_id"],"change_reason":"补入确认实播"})
        revised = self.rows(shares)
        self.assertEqual([Decimal(r["allocated_amount"]) for r in revised],[Decimal("436.36"),Decimal("763.64")])
        self.assertTrue(all(r["revision_no"] == 2 and not r["needs_review"] for r in revised))

    def test_sole_host_without_live_seconds_records_decision_and_rechecks_scope(self):
        from apps.pm.allocation_models import LaborAllocationBatch
        from apps.pm.services.count_shares import labor_basis_changed
        from apps.pm.services.operations import record_project_member
        first, second = create_projects(self.job, self.dept, self.other)
        job, assignment, social = create_employee("NO-LIVE", self.dept)
        payroll = self.payroll(job, assignment, social)
        costs, shares = "/api/hr/employee-costs/", "/api/pm/labor-shares/"
        self.post(costs, {"payroll_record_ids":[payroll], "social_input_id":social.pk})
        cost, = self.rows(costs)
        self.post(f"{costs}{cost['id']}/confirm_cost/")
        key = {"cost_id":cost["id"]}
        self.post(shares+"live-review/", key, 400)
        room = first.room_links.get()
        midmonth = date(2026,11,16)
        record_project_member(project_id=first.pk, project_room_id=room.pk, employee_id=job.employee_id,
                              role_code="HOST", valid_from=midmonth)
        self.post(shares+"live-review/", key, 400)
        member = record_project_member(project_id=first.pk, project_room_id=room.pk, employee_id=job.employee_id,
                                       role_code="HOST", valid_from=MONTH, valid_to=midmonth)
        report = self.post(shares+"live-review/", key, 200).json()
        self.assertEqual((report["mode"], report["projects"][0]["amount"]), ("MANUAL",None))
        self.post(shares, key, 400)
        request = {**key, "basis":report["basis"], "prior_batch_id":None}
        for invalid in ({}, {"decision":"ALLOCATE"}, {"decision":"DEFER","change_reason":"  "}):
            self.post(shares+"live-confirm/", {**request, **invalid}, 400)
        self.assertFalse(LaborAllocationBatch.objects.exists())
        pending = {**request, "decision":"DEFER", "change_reason":"停播原因待核对"}
        self.post(shares+"live-confirm/", pending)
        self.post(shares+"live-confirm/", pending)
        batch = LaborAllocationBatch.objects.get()
        self.assertEqual(batch.unallocated_total, Decimal("1200"))
        self.assertFalse(labor_basis_changed(batch))
        self.assertEqual(self.rows(shares), [])
        report = self.post(shares+"live-review/", key, 200).json()
        self.assertEqual((report["prior_decision"], report["prior_reason"]), ("DEFER", "停播原因待核对"))
        allocated = {**request, "prior_batch_id":batch.pk, "decision":"ALLOCATE", "change_reason":"确认品牌停播，人工计入项目"}
        self.post(shares+"live-confirm/", allocated)
        self.post(shares+"live-confirm/", allocated)
        row, = self.rows(shares)
        self.assertEqual((row["allocated_amount"],row["project_id"],row["revision_no"]), ("1200.00",first.pk,2))
        self.post(shares+"live-confirm/", pending, 400)
        record_project_member(project_id=second.pk, project_room_id=second.room_links.get().pk,
                              employee_id=job.employee_id, role_code="HOST", valid_from=date(2026,11,15))
        self.assertTrue(self.rows(shares)[0]["needs_review"])
        self.post(shares+"live-review/", key, 400)
        self.post(shares+"live-confirm/", allocated, 400)
        # 迟到的实播转为真实时长；原人工决定不能继续提交，即使新结果恰好也是全额。
        from apps.pm.models import LiveSession
        from apps.pm.services.operations import confirm_live_participant, record_live_participant
        session = LiveSession.objects.filter(project_room=room).order_by('business_date').first()
        confirm_live_participant(record_live_participant(session_id=session.pk, member_id=member.pk,
            employee_id=job.employee_id, role_code="HOST", joined_at=session.actual_start_at,
            left_at=session.actual_end_at).pk)
        live = self.post(shares+"live-review/", key, 200).json()
        self.assertEqual((live["mode"],live["projects"][0]["amount"]), ("LIVE","1200.00"))
        self.post(shares+"live-confirm/", {**allocated, "prior_batch_id":live["prior_batch_id"]}, 400)
        self.post(shares+"live-confirm/", {**key, "basis":live["basis"], "prior_batch_id":live["prior_batch_id"],
                                          "change_reason":"补录实播后按实际时长分摊"})
        current, = self.rows(shares)
        self.assertEqual((current["revision_no"],current["method_code"],current["needs_review"]), (3,"LIVE_TIME",False))

    def test_binding_options_current_search_pagination_and_replacement(self):
        target = f"/api/hr/employees/{self.assignment.pk}/"
        options = target+"bind_account/options/"
        self.user.display_name = "同名候选"
        self.user.save(update_fields=["display_name"])
        users = [User.objects.create_user(f"matching-{i:02}", PASSWORD, display_name="同名候选") for i in range(21)]
        inactive = users[-1]
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        other = create_employee("BOUND",self.other)[1]
        self.post(f"/api/hr/employees/{other.pk}/bind_account/",{"account_id":users[0].pk})
        self.assertEqual(self.client.get(options).json()["results"],[])
        result = self.client.get(options,{"q":"同名候选","page_size":10,"page":2})
        self.assertEqual(result.status_code,200)
        self.assertIn("no-store",result.headers["Cache-Control"])
        self.assertEqual(result.json()["count"],20)
        self.assertEqual(len(result.json()["results"]),10)
        self.assertEqual(set(result.json()["results"][0]),{"id","username","display_name"})
        for user in (inactive,users[0]):
            self.assertEqual(self.client.get(options,{"q":user.username}).json()["count"],0)
        self.post(target+"bind_account/",{"account_id":self.user.pk})
        current = self.client.get(target+"unbind_account/options/").json()["current"]
        self.assertEqual(current["username"],self.user.username)
        self.post(target+"bind_account/",{"account_id":users[1].pk,"expected_account_id":current["id"]})
        self.post(target+"unbind_account/",{"expected_account_id":current["id"]},400)
        self.assertEqual(self.client.get(options).json()["current"]["id"],users[1].pk)
        self.assertEqual(self.client.get(target+"unbind_account/options/",{"q":"同名候选"}).status_code,400)
        self.assertEqual(self.client.get(options,{"q":"x"*65}).status_code,400)
        sign_in(self.client,self.user.username)
        self.assertEqual(self.client.get(options,{"q":"同名候选"}).status_code,403)

    def test_salary_self_binding_same_department_revocation_and_no_cross_binding(self):
        a = self.payroll(self.job, self.assignment, self.social)
        others = [self.payroll(*create_employee(key, dept)) for key, dept in (("B",self.dept),("C",self.other))]
        target = f"/api/hr/employees/{self.assignment.pk}/"
        self.post(target + "bind_account/", {"account_id":self.user.pk})
        another = Assignment.objects.exclude(pk=self.assignment.pk).first()
        self.post(f"/api/hr/employees/{another.pk}/bind_account/", {"account_id":self.user.pk}, 400)
        rule = GrantRule("hr.payroll.action.view", "SELF", fields=(FieldRule("hr.payroll.field.net_amount", "PLAIN"),))
        role = self.role("self-read", (rule,), protected=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.assertEqual(self.rows("/api/hr/payroll/"), [{"id":a, "net_amount":"880.00"}])
        self.assertEqual(self.client.get(f"/api/hr/payroll/{a}/").json(),{"id":a,"net_amount":"880.00"})
        for row_id in others:
            self.assertEqual(self.client.get(f"/api/hr/payroll/{row_id}/").status_code,403)
        # 另一个管理员会话解除绑定后，员工原会话下次查询即收到空列表。
        admin_client = Client(enforce_csrf_checks=True)
        sign_in(admin_client,self.root.username)
        self.assertEqual(submit(admin_client,target+"unbind_account/",{"expected_account_id":self.user.pk}).status_code,204)
        self.assertEqual(self.rows("/api/hr/payroll/"),[])
        self.assertEqual(self.client.get(f"/api/hr/payroll/{a}/").status_code,403)
        self.assertEqual(self.client.get("/api/hr/payroll-runs/").status_code, 403)
        self.post(target + "bind_account/", {"account_id":self.root.pk}, 403)
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.user.pk, remove=True)
        self.assertEqual(self.client.get("/api/hr/payroll/").status_code, 403)

    def test_wage_revision_preserves_confirmed_result_until_replacement(self):
        first = self.payroll(self.job, self.assignment, self.social)
        url = "/api/hr/payroll-runs/"
        self.post(f"{url}{first}/revise/", {"change_reason":"复核出勤以后另存版本"})
        self.post(f"{url}{first}/revise/", {"change_reason":"复核出勤以后另存版本"})
        self.assertEqual([r["batch_revision"] for r in self.rows(url)], [1, 2])
        self.assertEqual([r["id"] for r in self.rows("/api/hr/payroll/")], [first])
