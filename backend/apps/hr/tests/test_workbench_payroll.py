"""正式 Session 下验证工资历史归属、有效实发、按行字段授权与成功审计。"""

from datetime import date
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.models import Assignment, PayrollBatch
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.hr.services.payroll import (
    FeedbackSource, confirm_payroll_gross, confirm_payroll_net, confirmed_net_amount, create_payroll_batch,
    prepare_payroll, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WorkbenchPayrollTests(TestCase):
    month = date(2026, 10, 1)
    end = date(2026, 11, 1)
    path = "/api/hr/payroll/"

    def setUp(self):
        self.root = User.objects.create_superuser("payroot", PASSWORD, must_change_password=False)
        self.reader = User.objects.create_user("payreader", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="ONE", name="原计薪部门")
        self.other = Department.objects.create(code="TWO", name="其他部门")
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.reader.username).status_code, 200)
        self.batch = self.new_batch()
        self.job, self.row, self.attendance, self.social = self.payroll("101", self.dept)
        _, self.outside, _, _ = self.payroll("202", self.other)

    def new_batch(self, previous=None):
        return create_payroll_batch(batch_code="RBAC-PAY", period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, batch_kind_code=PayrollBatch.Kind.REGULAR,
                                    supersedes_id=previous.pk if previous else None, change_reason="更正" if previous else "")

    def payroll(self, code, dept):
        job = hire_employee(full_name="测试人员" + code, employee_no=code, hired_on=self.month,
                            assignment=AssignmentDetails(dept.pk, "运营", Assignment.EmploymentType.REGULAR))
        confirm_wage_standard(record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "底薪", "amount": "650.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=code, source_version_key="1",
        ).pk)
        attendance = confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month, unit_code="DAY",
            required_units="20", credited_units="20", source=AttendanceSource("MANUAL", code, "1"),
        ).pk)
        gross = confirm_payroll_gross(prepare_payroll(batch_id=self.batch.pk, employment_id=job.pk, attendance_id=attendance.pk).pk)
        social = confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, source_system_code="FINANCE", source_record_key=code,
            source_version_key="1", personal_amount="30.00", employer_amount="50.00",
        ).pk)
        return job, self.confirm_net(gross, social), attendance, social

    def confirm_net(self, gross, social):
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="20.00",
                                  source=FeedbackSource("FINANCE", str(gross.pk), "1"))
        return confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=social.pk)

    def grant(self, role, department, state, *, month=False):
        fields = [FieldRule("hr.payroll.field.net_amount", state)]
        if month:
            fields.append(FieldRule("hr.payroll.field.period_month", "PLAIN"))
        rule = GrantRule("hr.payroll.action.view", "CUSTOM", (department.pk,), tuple(fields))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=role.pk, grants=(rule,))
        assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.reader.pk)

    def test_history_hidden_masked_and_out_of_scope_do_not_decrypt(self):
        transfer_assignment(employment_id=self.job.pk, effective_on=self.end, change_reason="次月调动",
                            assignment=AssignmentDetails(self.other.pk, "运营", Assignment.EmploymentType.REGULAR))
        role = create_role(actor=self.root, catalog=self.catalog, code="limited", name="部门查询", protected=False)
        with patch("apps.hr.payroll_api.confirmed_net_amount", side_effect=AssertionError("未获明文授权")) as decrypt:
            self.assertEqual(self.client.get(self.path).status_code, 403)
            self.grant(role, self.dept, "HIDDEN")
            self.assertEqual(self.client.get(self.path).json()["results"], [{"id": self.row.pk}])
            self.assertEqual(self.client.get(self.path, {"period_month": "2026-10"}).status_code, 403)
            self.grant(role, self.dept, "MASKED")
            self.assertEqual(self.client.get(self.path).json()["results"], [{"id": self.row.pk, "net_amount": "***"}])
            decrypt.assert_not_called()
        with self.assertRaises(PermissionDenied):
            self.grant(role, self.dept, "PLAIN")
        events = AuditLog.objects.filter(actor=self.reader, resource_code="hr.payroll", action="policy.read")
        self.assertEqual(list(events.values_list("target_id", "detail")), [(str(self.row.pk), {"operation": "view"})])

    def test_plain_amount_decrypts_only_in_its_own_grant_and_requires_audit(self):
        plain = create_role(actor=self.root, catalog=self.catalog, code="payreview", name="授权核薪")
        masked = create_role(actor=self.root, catalog=self.catalog, code="payother", name="部门摘要", protected=False)
        self.grant(plain, self.dept, "PLAIN", month=True)
        self.grant(masked, self.other, "MASKED", month=True)
        with patch("apps.hr.payroll_api.confirmed_net_amount", wraps=confirmed_net_amount) as decrypt:
            page = self.client.get(self.path, {"period_month": "2026-10"}).json()
            self.assertEqual([(row["id"], row["net_amount"]) for row in page["results"]],
                             [(self.row.pk, "600.00"), (self.outside.pk, "***")])
            self.assertEqual([call.args[0].pk for call in decrypt.call_args_list], [self.row.pk])
        with patch("apps.infra.services.authorization_audit.record_read", side_effect=RuntimeError("测试审计失败")):
            failed = self.client.get(self.path)
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn("600.00", failed.content.decode())

    def test_net_replacement_is_per_employment_and_month_is_strict(self):
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        next_batch = self.new_batch(previous=self.batch)
        gross = confirm_payroll_gross(prepare_payroll(batch_id=next_batch.pk, employment_id=self.job.pk,
                                                      attendance_id=self.attendance.pk).pk)
        ids = lambda: {row["id"] for row in self.client.get(self.path).json()["results"]}
        self.assertEqual(ids(), {self.row.pk, self.outside.pk})
        replacement = self.confirm_net(gross, self.social)
        self.assertEqual(ids(), {replacement.pk, self.outside.pk})
        self.assertEqual(self.client.get(self.path, {"period_month": "2026-11"}).json()["count"], 0)
        self.assertEqual(self.client.get(self.path, {"period_month": "2026-13"}).status_code, 400)
        self.assertEqual(self.client.get(self.path, {"net_amount": "600.00"}).status_code, 400)

    def test_supplement_keeps_frozen_amount_and_deduplicates_source(self):
        detail_url = f"{self.path}{self.row.pk}/"
        command = detail_url + "supplement/"
        data = {"supplement_month": "2026-11-01", "adjustment_amount": "-10.00",
                "source_record_key": "CORR-101", "reason": "工资补差核对"}
        self.assertEqual(submit(self.client, command, data).status_code, 403)
        role = create_role(actor=self.root, catalog=self.catalog, code="netread", name="实发查询", protected=False)
        self.grant(role, self.dept, "MASKED")
        self.assertEqual(self.client.get(detail_url).json(), {"id": self.row.pk, "net_amount": "***"})
        self.assertEqual(submit(self.client, command, data).status_code, 403)

        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        self.assertEqual(submit(self.client, command, data).status_code, 204)
        self.assertEqual(submit(self.client, command, data).status_code, 204)
        self.assertEqual(submit(self.client, command, {**data, "adjustment_amount": "-11.00"}).status_code, 400)
        detail = self.client.get(detail_url).json()
        self.assertEqual(detail["net_amount"], "600.00")
        self.assertTrue(any(line["wage_standard_id"] for line in detail["payroll_lines"]))
        self.assertEqual([(r["status_code"], r["adjustment_amount"]) for r in detail["supplements"]], [("DRAFT", "-10.00")])
