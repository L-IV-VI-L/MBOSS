"""核对同一员工跨任用、批次更正以及隔离查询。"""

import re
from base64 import b64encode
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, Employee, Employment, PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll import (
    FeedbackSource, _social_allocation_context, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net, create_payroll_batch,
    open_pending_payroll, prepare_payroll, record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_employee_summary import (
    get_employee_month_payroll_summary, get_month_payment_overview, list_employee_month_payroll_options,
)
from apps.hr.services.payroll_versions import effective_payroll_records
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department


MONTH = date(2026, 11, 1)
END = date(2026, 12, 1)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="employee-month-test", MBOSS_PAYROLL_KEYS={"employee-month-test": b64encode(b"u" * 32).decode()})
class EmployeeMonthPayrollTests(TestCase):
    def setUp(self):
        self.original_department = Department.objects.create(code="OLD", name="原任职部门")
        self.new_department = Department.objects.create(code="NEW", name="再入职部门")
        self.old = hire_employee(full_name="跨任用样例", employee_no="OLD0001", hired_on=date(2026, 10, 1),
                                 assignment=AssignmentDetails(self.original_department.pk, "运营", Assignment.EmploymentType.REGULAR))
        leave_employment(employment_id=self.old.pk, left_on=date(2026, 11, 10))
        self.old.refresh_from_db()
        self.new = rehire_employee(employee_id=self.old.employee_id, employee_no="NEW0002", hired_on=date(2026, 11, 14),
                                   assignment=AssignmentDetails(self.new_department.pk, "运营", Assignment.EmploymentType.REGULAR))
        self.batch = self._batch("EMPLOYEE-202611")

    def _batch(self, code, *, previous=None, kind=PayrollBatch.Kind.REGULAR):
        return create_payroll_batch(batch_code=code, period_month=MONTH, business_period_start=MONTH, business_period_end=END,
                                    batch_kind_code=kind, supersedes_id=previous.pk if previous else None,
                                    change_reason="工资版本核对" if previous else "")

    def _attendance(self, job, amount):
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=job.hired_on,
            valid_to=job.left_on + timedelta(days=1) if job.left_on else None,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": amount, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"employee-wage-{job.pk}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        return confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=MONTH,
            source=AttendanceSource("MANUAL", f"employee-attendance-{job.pk}", "1"),
            unit_code="DAY", required_units="10", credited_units="10",
        ).pk)

    def _draft(self, job, attendance, batch=None):
        return prepare_payroll(batch_id=(batch or self.batch).pk, employment_id=job.pk, attendance_id=attendance.pk)

    def _summary(self):
        return get_employee_month_payroll_summary(employee_id=self.old.employee_id, period_month=MONTH)

    def _confirm_net(self, row, tax_amount, social):
        tax = record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount=tax_amount,
                                  source=FeedbackSource("FINANCE", f"employee-tax-{row.pk}", "1"))
        return confirm_payroll_net(row.pk, social_input_id=social.pk, tax_input_id=tax.pk,
                                   personal_social_amount="5.00", social_allocation_note="两次任用核定分摊")

    def test_payroll_details_keep_each_employment_share_separate_from_month_bill(self):
        from apps.core.models import User
        from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
        from apps.rbac.services.catalog import synchronize_catalog
        from apps.rbac.services.registry import get_catalog

        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            admin = User.objects.create_superuser("split_pay", PASSWORD, must_change_password=False)
            synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
            sign_in(self.client, admin.username)
        social = confirm_social_input(record_social_input(employee_id=self.old.employee_id, period_month=MONTH,
            source_system_code="FINANCE", source_record_key="monthly-share", source_version_key="1",
            personal_amount="10", employer_amount="0").pk)
        for job in (self.old, self.new):
            gross = confirm_payroll_gross(self._draft(job, self._attendance(job, "100")).pk)
            row = self._confirm_net(gross, "0", social)
            response = self.client.get(f"/api/hr/payroll/{row.pk}/")
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()
            self.assertEqual(result["personal_social_amount"],"5.00")
            self.assertEqual(result["adopted_social_bill"]["personal"],"10.00")
            self.assertEqual(result["adopted_social_bill"]["employer"],"0.00")

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 27))
    def test_project_month_total_covers_both_employments_with_one_matching_project(self, _today):
        from apps.core.models import User
        from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
        from apps.pm.models import Client as BrandClient, Project
        from apps.pm.services.operations import record_project_member
        from apps.rbac.services.catalog import synchronize_catalog
        from apps.rbac.services.registry import get_catalog
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            admin=User.objects.create_superuser("two_jobs_pay",PASSWORD,must_change_password=False)
            synchronize_catalog(get_catalog(),publish_workbench=True,enable_workbench=True)
            sign_in(self.client,admin.username)
        social=confirm_social_input(record_social_input(employee_id=self.old.employee_id,period_month=MONTH,
            source_system_code="FINANCE",source_record_key="month-total",source_version_key="1",
            personal_amount="10",employer_amount="0").pk)
        for job in (self.old,self.new):
            self._confirm_net(confirm_payroll_gross(self._draft(job,self._attendance(job,"100")).pk),"0",social)
        brand=BrandClient.objects.create(client_code="M",code_month=MONTH,sequence_no=1,name="月合计客户",
            create_request_key="month-total",create_request_fingerprint="a"*64)
        project=Project.objects.create(project_code="M",code_month=MONTH,sequence_no=1,client=brand,
            department=self.original_department,name="原任用项目",starts_on=MONTH,create_request_key="month-total",
            create_request_fingerprint="a"*64)
        record_project_member(project_id=project.pk,employee_id=self.old.employee_id,role_code="MANAGER",
                              valid_from=MONTH,valid_to=self.old.left_on+timedelta(days=1))
        result=self.client.get("/api/hr/payroll/",{"project_id":project.pk,"page_size":1})
        self.assertEqual(result.status_code,200,result.content)
        self.assertEqual(result.json()["count"],1)
        item=result.json()["results"][0]
        calendar = f"/api/hr/payroll/{item['id']}/income-calendar/"
        month_rows = self.client.get(calendar).json()
        self.assertEqual(month_rows["count"], 2)
        self.assertCountEqual([row["employee_no"] for row in month_rows["results"]], ["OLD0001", "NEW0002"])
        self.assertEqual(month_rows["totals"], [{"currency_code":"CNY", "gross_amount":"200.00", "net_amount":"190.00"}])
        roster_url = f"/api/hr/employees/{self.old.assignments.get().pk}/income-calendar/"
        new_url = f"/api/hr/employees/{self.new.assignments.get().pk}/income-calendar/"
        for endpoint in (roster_url, new_url):
            for page_no in (1, 2):
                page = self.client.get(endpoint, {"page_size":1,"page":page_no,"period_month":"2026-11"}).json()
                self.assertEqual(page["count"], 2)
                self.assertEqual(page["totals"], month_rows["totals"])
                self.assertEqual(page["results"], [month_rows["results"][page_no-1]])
        self.assertEqual((item["employee_no"],item["net_amount"],item["employee_month_net"]),("OLD0001","95.00","190.00"))
        self.assertEqual((item["gross_amount"], item["employee_month_gross"]), ("100.00", "200.00"))
        record_project_member(project_id=project.pk,employee_id=self.new.employee_id,role_code="MANAGER",
                              valid_from=self.new.hired_on)
        for number in (1,2):
            page=self.client.get("/api/hr/payroll/",{"project_id":project.pk,"page":number,"page_size":1}).json()
            self.assertEqual(page["count"],2)
            self.assertEqual(page["results"][0]["employee_month_net"],"190.00")
            self.assertEqual(page["results"][0]["employee_month_gross"], "200.00")
        # 只能读原部门的核薪人，无法用合计推断再入职部门的工资。
        from apps.core.tests.workbench_role_fixtures import create_operator
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            user=create_operator(admin=admin,catalog=get_catalog(),username="old_dept_pay",password=PASSWORD,
                department=self.original_department,department_ids=(self.original_department.pk,),menus=("hr.payroll",),
                rights={"hr.employee":"view","hr.payroll":"view","pm.member":"view","pm.project":"view"})
            sign_in(self.client,user.username)
        page=self.client.get("/api/hr/payroll/",{"project_id":project.pk}).json()
        self.assertEqual(page["count"],1)
        self.assertEqual(page["results"][0]["employee_month_net"],"95.00")
        self.assertEqual(page["results"][0]["employee_month_gross"], "100.00")
        self.assertEqual(self.client.get(calendar).json()["totals"][0]["net_amount"], "95.00")
        self.assertEqual(self.client.get(roster_url, {"period_month":"2026-11"}).json()["totals"][0]["net_amount"], "95.00")
        self.assertEqual(self.client.get(new_url, {"period_month":"2026-11"}).status_code, 403)

        # 可查两份实发，但只有原部门应发可读。跨页合计不能据此反推出另一笔应发。
        from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
        with override_settings(PASSWORD_HASHERS=FAST_HASHERS):
            both = create_operator(admin=admin, catalog=get_catalog(), username="two_dept_net", password=PASSWORD,
                department=self.original_department, department_ids=(self.original_department.pk, self.new_department.pk),
                menus=("hr.payroll",), rights={"hr.employee":"view","hr.payroll":"view","pm.member":"view","pm.project":"view"},
                read_fields={"hr.payroll":{"employee_no","period_month","currency_code","net_amount"}})
            role = create_role(actor=admin, catalog=get_catalog(), code="first_gross", name="原部门应发")
            grant = GrantRule("hr.payroll.action.view", "CUSTOM", (self.original_department.pk,),
                              (FieldRule("hr.payroll.field.gross_amount", "PLAIN"),))
            replace_authorizations(actor=admin, catalog=get_catalog(), role_id=role.pk, grants=(grant,))
            assign_role(actor=admin, catalog=get_catalog(), role_id=role.pk, user_id=both.pk)
            sign_in(self.client, both.username)
        page = self.client.get("/api/hr/payroll/", {"project_id":project.pk, "page_size":1}).json()
        first = page["results"][0]
        self.assertEqual((first["gross_amount"], first["employee_month_gross"], first["employee_month_net"]),
                         ("100.00", "***", "190.00"))
        second = self.client.get("/api/hr/payroll/", {"project_id":project.pk, "page_size":1, "page":2}).json()["results"][0]
        self.assertNotIn("employee_month_gross", second)
        self.assertEqual(second["employee_month_net"], "190.00")
        calendar_page = self.client.get(calendar, {"page":1, "page_size":1}).json()
        self.assertEqual(calendar_page["count"], 2)
        self.assertEqual(calendar_page["totals"], [{"currency_code":"CNY", "gross_amount":"***", "net_amount":"190.00"}])
        next_page = self.client.get(calendar, {"page":2, "page_size":1}).json()
        self.assertEqual(next_page["totals"], calendar_page["totals"])
        self.assertNotIn("gross_amount", next_page["results"][0])
        # 模拟另一币种的存量记录。即使该币种的原单在第二页，两个合计也在第一页分别列出。
        PayrollRecord.objects.filter(pk=next_page["results"][0]["id"]).update(currency_code="USD")
        groups = self.client.get(calendar, {"page_size":1}).json()["totals"]
        self.assertEqual(groups, [{"currency_code":"CNY", "gross_amount":"100.00", "net_amount":"95.00"},
                                  {"currency_code":"USD", "net_amount":"95.00"}])

    def test_groups_same_stable_employee_by_batch_kind_and_currency_with_frozen_amounts(self):
        old = confirm_payroll_gross(self._draft(self.old, self._attendance(self.old, "100.01")).pk)
        new = confirm_payroll_gross(self._draft(self.new, self._attendance(self.new, "200.02")).pk)
        social = confirm_social_input(record_social_input(
            employee_id=self.old.employee_id, period_month=MONTH, source_system_code="FINANCE", source_record_key="employee-social",
            source_version_key="1", personal_amount="10.00", employer_amount="0",
        ).pk)
        self._confirm_net(old, "0", social)
        self._confirm_net(new, "10", social)
        record_payment_feedback(payroll_id=new.pk, payment_status_code="PAID", occurred_at=timezone.now(), payment_amount="185.02",
                                source=FeedbackSource("FINANCE", "employee-payment", "1"))
        supplemental = self._batch("EMPLOYEE-SUPPLEMENT-202611", kind=PayrollBatch.Kind.SUPPLEMENT)
        adjustment = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=self.old.pk, period_month=MONTH, category_code="CORRECTION", amount="25.00", reason="历史任用补差",
            source=FeedbackSource("MANUAL", "employee-correction", "1"), original_payroll_id=old.pk,
        ).pk)
        supplement_row = prepare_payroll(batch_id=supplemental.pk, employment_id=self.old.pk, adjustment_ids=[adjustment.pk])
        confirm_payroll_gross(supplement_row.pk)
        adhoc = self._batch("EMPLOYEE-ADHOC-202611", kind=PayrollBatch.Kind.ADHOC)
        independent = open_pending_payroll(batch_id=adhoc.pk, employee_id=self.old.employee_id)
        # 测试存量记录的币种隔离，待补齐的金额仍为空。
        PayrollRecord.objects.filter(pk=independent.pk).update(currency_code="USD")
        other = hire_employee(full_name="不同员工", employee_no="OTHER01", hired_on=MONTH,
                              assignment=AssignmentDetails(self.new_department.pk, "运营", Assignment.EmploymentType.REGULAR))
        open_pending_payroll(batch_id=self.batch.pk, employee_id=other.employee_id)

        summary = self._summary()
        self.assertEqual((summary["employee_id"], summary["record_count"], summary["current_record_count"]), (self.old.employee_id, 4, 4))
        groups = {(group["batch_kind_code"], group["currency_code"]): group for group in summary["groups"]}
        regular = groups[("REGULAR", "CNY")]
        self.assertEqual(regular["gross"], {"amount": "300.03", "count": 2, "complete": True})
        self.assertEqual(regular["tax"], {"amount": "10.00", "count": 2, "complete": True})
        self.assertEqual(regular["net"], {"amount": "280.03", "count": 2, "complete": True})
        self.assertEqual(regular["paid"], {"amount": "185.02", "count": 1, "complete": False})
        self.assertEqual((regular["confirmed_net_count"], regular["payment_counts"]["none"], regular["payment_counts"]["paid"]), (2, 1, 1))
        self.assertEqual(groups[("SUPPLEMENT", "CNY")]["gross"]["amount"], "25.00")
        self.assertEqual(groups[("SUPPLEMENT", "CNY")]["pending_tax_count"], 1)
        self.assertIsNone(groups[("ADHOC", "USD")]["gross"]["amount"])
        self.assertEqual(groups[("ADHOC", "USD")]["pending_gross_count"], 1)
        records = {row["payroll_id"]: row for row in summary["records"]}
        self.assertEqual((records[old.pk]["employee_no"], records[old.pk]["department_name"], records[old.pk]["tax_amount"]),
                         ("OLD0001", "原任职部门", "0.00"))
        self.assertEqual((records[new.pk]["employee_no"], records[new.pk]["department_name"], records[new.pk]["business_period_end"]),
                         ("NEW0002", "再入职部门", "2026-12-01"))
        self.assertEqual(records[supplement_row.pk]["employment_id"], self.old.pk)

    def test_registered_revision_never_falls_back_when_an_employment_is_missing(self):
        old_attendance = self._attendance(self.old, "100.01")
        new_attendance = self._attendance(self.new, "200.02")
        original = confirm_payroll_gross(self._draft(self.old, old_attendance).pk)
        prior_new = confirm_payroll_gross(self._draft(self.new, new_attendance).pk)
        revised = self._batch(self.batch.batch_code, previous=self.batch)
        empty = self._summary()
        self.assertEqual((empty["current_record_count"], empty["historical_record_count"], empty["missing_current_count"]), (0, 2, 2))
        self.assertEqual(empty["groups"][0]["gross"], {"amount": None, "count": 0, "complete": False})
        self.assertEqual({row["payroll_id"]: row["version_state_code"] for row in empty["records"]},
                         {original.pk: "HISTORICAL", prior_new.pk: "HISTORICAL"})
        self.assertEqual({row["previous_payroll_id"] for row in empty["missing_current"]}, {original.pk, prior_new.pk})
        current = confirm_payroll_gross(self._draft(self.old, old_attendance, revised).pk)
        pending = self._summary()
        self.assertEqual(pending["groups"][0]["gross"], {"amount": "100.01", "count": 1, "complete": False})
        self.assertEqual(pending["missing_current"][0]["batch_id"], revised.pk)
        self.assertEqual(pending["missing_current"][0]["employment_id"], self.new.pk)
        self.assertEqual(pending["missing_current"][0]["reason_code"], "MISSING")
        revised_new = self._draft(self.new, new_attendance, revised)
        PayrollRecord.objects.filter(pk=revised_new.pk).update(status_code=RecordStatus.VOID)
        void = self._summary()
        self.assertEqual((void["missing_current_count"], void["void_record_count"]), (1, 1))
        self.assertEqual(void["missing_current"][0]["reason_code"], "VOID")
        rows = {row["payroll_id"]: row for row in void["records"]}
        self.assertEqual(rows[current.pk]["version_state_code"], "CURRENT")
        self.assertIsNone(rows[revised_new.pk]["gross_amount"])
        self.assertEqual(rows[prior_new.pk]["gross_amount"], "200.02")

    def test_social_usage_keeps_each_effective_net_row_through_partial_revisions(self):
        attendance_a = self._attendance(self.old, "100.01")
        attendance_b = self._attendance(self.new, "200.02")
        social = confirm_social_input(record_social_input(
            employee_id=self.old.employee_id, period_month=MONTH, source_system_code="FINANCE",
            source_record_key="employee-social", source_version_key="1", personal_amount="10.00", employer_amount="0",
        ).pk)
        original_a = self._confirm_net(confirm_payroll_gross(self._draft(self.old, attendance_a).pk), "0", social)
        original_b = self._confirm_net(confirm_payroll_gross(self._draft(self.new, attendance_b).pk), "0", social)
        v2 = self._batch(self.batch.batch_code, previous=self.batch)
        revised_a = confirm_payroll_gross(self._draft(self.old, attendance_a, v2).pk)
        self.assertSetEqual(set(effective_payroll_records("net").values_list("pk", flat=True)), {original_a.pk, original_b.pk})
        self.assertSetEqual(set(effective_payroll_records("gross").values_list("pk", flat=True)), {revised_a.pk, original_b.pk})
        self.assertEqual(_social_allocation_context(revised_a, social)[2], Decimal("5.00"))
        self._confirm_net(revised_a, "0", social)

        v3 = self._batch(self.batch.batch_code, previous=v2)
        revised_b = confirm_payroll_gross(self._draft(self.new, attendance_b, v3).pk)
        self.assertEqual(_social_allocation_context(revised_b, social)[2], Decimal("5.00"))
        self._confirm_net(revised_b, "0", social)
        self.assertSetEqual(set(effective_payroll_records("net").values_list("pk", flat=True)), {revised_a.pk, revised_b.pk})

        adjustment = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=self.old.pk, period_month=MONTH, category_code="CORRECTION", amount="10", reason="独立补差",
            original_payroll_id=revised_a.pk, source=FeedbackSource("MANUAL", "test-social-supplement", "1"),
        ).pk)
        supplement = self._batch("EMPLOYEE-SOCIAL-SUPPLEMENT", kind=PayrollBatch.Kind.SUPPLEMENT)
        draft = prepare_payroll(batch_id=supplement.pk, employment_id=self.old.pk, adjustment_ids=[adjustment.pk])
        gross = confirm_payroll_gross(draft.pk)
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="0",
                                  source=FeedbackSource("FINANCE", "test-social-supplement-tax", "1"))
        amounts = dict(social_input_id=social.pk, tax_input_id=tax.pk, social_allocation_note="本次为差额补发")
        with self.assertRaisesMessage(ValidationError, "任用分配合计超过"):
            confirm_payroll_net(gross.pk, personal_social_amount="1", **amounts)
        net = confirm_payroll_net(gross.pk, personal_social_amount="0", **amounts)
        self.assertEqual(net.status_code, RecordStatus.CONFIRMED)

    def test_payment_overview_counts_departed_and_deduplicates_rehire_until_all_paid(self):
        departed = hire_employee(full_name="当月离职待核算", employee_no="DEPARTED01", hired_on=MONTH,
                                 assignment=AssignmentDetails(self.original_department.pk, "运营", Assignment.EmploymentType.REGULAR))
        leave_employment(employment_id=departed.pk, left_on=date(2026, 11, 5))
        old = confirm_payroll_gross(self._draft(self.old, self._attendance(self.old, "100.00")).pk)
        new = confirm_payroll_gross(self._draft(self.new, self._attendance(self.new, "200.00")).pk)
        social = confirm_social_input(record_social_input(
            employee_id=self.old.employee_id, period_month=MONTH, source_system_code="FINANCE", source_record_key="employee-social",
            source_version_key="1", personal_amount="10", employer_amount="0",
        ).pk)
        self._confirm_net(old, "0", social)
        self._confirm_net(new, "0", social)
        self._batch(self.batch.batch_code, previous=self.batch)
        occurred = timezone.make_aware(datetime(2026, 12, 5, 12))
        record_payment_feedback(payroll_id=old.pk, payment_status_code="PAID", occurred_at=occurred, payment_amount="95",
                                source=FeedbackSource("FINANCE", "employee-old-pay", "1"))
        summary = get_month_payment_overview(period_month=MONTH)
        by_person = {item["employee_id"]: item for item in summary["items"]}
        person = by_person[self.old.employee_id]
        self.assertEqual((summary["owed_count"], summary["paid_count"]), (2, 0))
        self.assertFalse(person["is_paid"])
        self.assertEqual(person["employment_ids"], [self.old.pk, self.new.pk])
        self.assertEqual(person["payment_status_code"], "PARTIALLY_PAID")
        self.assertTrue(by_person[departed.employee_id]["pending_calculation"])
        record_payment_feedback(payroll_id=new.pk, payment_status_code="PAID", occurred_at=occurred, payment_amount="195",
                                source=FeedbackSource("FINANCE", "employee-new-pay", "1"))
        summary = get_month_payment_overview(period_month=MONTH)
        person = next(item for item in summary["items"] if item["employee_id"] == self.old.employee_id)
        self.assertEqual((summary["owed_count"], summary["paid_count"], person["paid_on"]), (2, 1, "2026-12-05"))
        self.assertTrue(person["is_paid"])
        test_database = settings.DATABASES["default"]["NAME"]
        with override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True), patch(
            "apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(test_database)),
        ):
            response = self.client.get("/api/preview/payroll/month-payment/", {"period_month": "2026-11-01"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), summary)
            self.assertIn("no-store", response.headers["Cache-Control"])

    def test_employee_search_is_bounded_and_can_match_old_and_new_work_numbers(self):
        Employee.objects.bulk_create([Employee(full_name=f"其他样例 {index:02}") for index in range(35)])
        other_ids = Employee.objects.filter(full_name__startswith="其他样例 ").order_by("pk").values_list("pk", flat=True)
        now = timezone.now()
        Employment.objects.bulk_create([
            Employment(employee_id=employee_id, episode_no=1, employee_no=f"OTHER{index:02}", hired_on=MONTH,
                       status_code=RecordStatus.CONFIRMED, confirmed_at=now)
            for index, employee_id in enumerate(other_ids)
        ])
        default = list_employee_month_payroll_options(period_month=MONTH)
        self.assertEqual((len(default["items"]), default["has_more"]), (30, True))
        for query in ("OLD0001", "new0002", "跨任用", str(self.old.employee_id)):
            with self.subTest(query=query):
                found = list_employee_month_payroll_options(period_month=MONTH, q=query)
                matched = [item for item in found["items"] if item["id"] == self.old.employee_id]
                self.assertEqual(matched, [{"id": self.old.employee_id, "name": "跨任用样例", "employee_nos": ["NEW0002", "OLD0001"]}])
        self.assertEqual(list_employee_month_payroll_options(period_month=END, q="OLD0001"), {"items": [], "has_more": False})
        history_only = Employee.objects.create(full_name="历史记录样例", record_state_code=Employee.State.ARCHIVED)
        open_pending_payroll(batch_id=self.batch.pk, employee_id=history_only.pk)
        revised = self._batch(self.batch.batch_code, previous=self.batch)
        self.assertEqual(list_employee_month_payroll_options(period_month=MONTH, q="历史记录"), {
            "items": [{"id": history_only.pk, "name": "历史记录样例", "employee_nos": []}], "has_more": False,
        })
        self.assertFalse(revised.records.exists())

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_month_summary_and_options_require_isolation_and_explicit_selection(self):
        base = "/api/preview/payroll/employee-month/"
        selected = {"employee_id": self.old.employee_id, "period_month": MONTH.isoformat()}
        search = {"period_month": MONTH.isoformat(), "q": "OLD0001"}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            summary = self.client.get(base, selected)
            self.assertEqual(summary.status_code, 200)
            self.assertEqual(summary.json(), self._summary())
            options = self.client.get(base + "options/", search)
            self.assertEqual(options.status_code, 200)
            self.assertEqual(options.json()["items"][0]["id"], self.old.employee_id)
            self.assertIn("no-store", summary["Cache-Control"])
            self.assertIn("no-store", options["Cache-Control"])
            self.assertEqual(self.client.get(base, {"period_month": MONTH.isoformat()}).status_code, 400)
            self.assertEqual(self.client.get(base, {**selected, "period_month": "2026-11-02"}).status_code, 400)
            self.assertEqual(self.client.get(base + "options/", search, REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            self.assertEqual(self.client.get(base, selected).status_code, 404)
