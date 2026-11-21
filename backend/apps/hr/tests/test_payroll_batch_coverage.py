"""工资批次任用覆盖的版本、来源阶段、分页及隔离 HTTP。"""

import re
from base64 import b64encode
from datetime import date, timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.hr.models import Assignment, PayrollAdjustment, PayrollBatch, PayrollRecord
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll import (
    FeedbackSource, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net, create_payroll_batch,
    open_pending_payroll, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_batch_coverage import PAGE_SIZE, _next_stage, get_payroll_batch_coverage
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="coverage-test", MBOSS_PAYROLL_KEYS={"coverage-test": b64encode(b"c" * 32).decode()})
class PayrollBatchCoverageTests(TransactionTestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)
    assignment = AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR)

    def _hire(self, number, *, hired_on=None, full_name=None):
        return hire_employee(full_name=full_name or f"批次覆盖样例 {number}", employee_no=number,
                             hired_on=hired_on or self.month, assignment=self.assignment)

    def _batch(self, code, **params):
        values = {"period_month": self.month, "business_period_start": self.month, "business_period_end": self.end}
        return create_payroll_batch(batch_code=code, **(values | params))

    def _trial(self, batch, job):
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=job.hired_on,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "600", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"coverage-wage-{job.pk}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month, confirm=True,
            unit_code="DAY", required_units="20", credited_units="15",
            source=AttendanceSource("MANUAL", f"coverage-attendance-{job.pk}", "1"),
        )
        return prepare_payroll(batch_id=batch.pk, employment_id=job.pk, attendance_id=attendance.pk)

    def _tax(self, row):
        return record_tax_feedback(
            payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount="0",
            source=FeedbackSource("FINANCE", f"coverage-tax-{row.pk}", "1"),
        )

    def _social(self, job):
        return confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, personal_amount="0", employer_amount="0",
            source_system_code="FINANCE", source_record_key=f"coverage-social-{job.pk}", source_version_key="1",
        ).pk)

    def test_filters_counts_and_pages_work_before_source_revalidation(self):
        batch = self._batch("COVER-PAGE", business_period_start=self.month + timedelta(days=2))
        for index in range(PAGE_SIZE + 1):
            self._hire(f"P{index:02d}")
        out = self._hire("OUT", hired_on=date(2026, 10, 1))
        leave_employment(employment_id=out.pk, left_on=self.month + timedelta(days=1))
        self._hire("NEXT", hired_on=self.end)
        with patch("apps.hr.services.payroll_batch_coverage._next_stage", wraps=_next_stage) as check:
            first = get_payroll_batch_coverage(batch_id=batch.pk)
            self.assertEqual(check.call_count, PAGE_SIZE)
            check.reset_mock()
            second = get_payroll_batch_coverage(batch_id=batch.pk, state="NOT_TRIED", page=2)
            self.assertEqual(check.call_count, 1)
        self.assertEqual(first["candidate_count"], PAGE_SIZE + 1)
        self.assertEqual(first["counts"]["NOT_TRIED"], PAGE_SIZE + 1)
        self.assertEqual(first["filtered_count"], PAGE_SIZE + 1)
        self.assertEqual(second["page"], 2)
        self.assertEqual(second["items"][0]["employee_no"], f"P{PAGE_SIZE:02d}")
        found = get_payroll_batch_coverage(batch_id=batch.pk, query=f"P{PAGE_SIZE:02d}")
        self.assertEqual(found["candidate_count"], 1)
        self.assertEqual(found["items"][0]["employee_no"], f"P{PAGE_SIZE:02d}")
        self.assertFalse(batch.records.exists())

    def test_rehire_and_unmatched_rows_are_distinct_and_exact_versions_do_not_mix(self):
        batch = self._batch("COVER-VERSION")
        former = self._hire("OLD001", full_name="同一员工")
        leave_employment(employment_id=former.pk, left_on=self.month + timedelta(days=8))
        current = rehire_employee(employee_id=former.employee_id, employee_no="NEW001",
                                    hired_on=self.month + timedelta(days=9), assignment=self.assignment)
        tried = self._trial(batch, current)
        # 待匹配草稿与已有任用结果使用各自分母。
        other = self._hire("COV-02", full_name="另一员工")
        unmatched = open_pending_payroll(batch_id=batch.pk, employee_id=other.employee_id)
        result = get_payroll_batch_coverage(batch_id=batch.pk, query="同一员工")
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual({row["employee_no"]: row["state_code"] for row in result["items"]},
                         {"OLD001": "NOT_TRIED", "NEW001": "GROSS_PENDING"})
        pending = get_payroll_batch_coverage(batch_id=batch.pk, state="UNMATCHED")
        self.assertEqual((pending["counts"]["UNMATCHED"], pending["filtered_count"]), (1, 1))
        self.assertEqual(pending["items"][0]["payroll_id"], unmatched.pk)
        self.assertIsNone(pending["items"][0]["employment_id"])
        successor = self._batch("COVER-VERSION", supersedes_id=batch.pk, change_reason="修订工资批次")
        old = get_payroll_batch_coverage(batch_id=batch.pk, query="NEW001")
        new = get_payroll_batch_coverage(batch_id=successor.pk, query="NEW001")
        self.assertFalse(old["current"])
        self.assertEqual((old["items"][0]["payroll_id"], old["items"][0]["next_stage"]), (tried.pk, None))
        self.assertEqual((new["items"][0]["state_code"], new["items"][0]["payroll_id"]), ("NOT_TRIED", None))

    def test_actual_gross_and_net_stages_distinguish_zero_from_absence(self):
        job = self._hire("ZERO")
        batch = self._batch("COVER-FEEDBACK")
        initial = get_payroll_batch_coverage(batch_id=batch.pk)["items"][0]
        self.assertEqual({item["code"] for item in initial["next_stage"]["issues"]},
                         {"ATTENDANCE_MISSING", "WAGE_COVERAGE_MISSING"})
        trial = self._trial(batch, job)
        gross_pending = get_payroll_batch_coverage(batch_id=batch.pk, state="GROSS_PENDING")
        self.assertEqual(gross_pending["items"][0]["next_stage"]["status_code"], "READY")
        frozen = confirm_payroll_gross(trial.pk)
        tax_pending = get_payroll_batch_coverage(batch_id=batch.pk, state="TAX_PENDING")
        self.assertEqual({issue["code"] for issue in tax_pending["items"][0]["next_stage"]["issues"]},
                         {"TAX_MISSING", "SOCIAL_MISSING"})
        tax = self._tax(frozen)
        net_pending = get_payroll_batch_coverage(batch_id=batch.pk, state="NET_PENDING")
        self.assertEqual([issue["code"] for issue in net_pending["items"][0]["next_stage"]["issues"]], ["SOCIAL_MISSING"])
        social = self._social(job)
        net_ready = get_payroll_batch_coverage(batch_id=batch.pk, state="NET_PENDING")["items"][0]
        self.assertEqual(net_ready["next_stage"]["status_code"], "READY")
        confirm_payroll_net(frozen.pk, social_input_id=social.pk, tax_input_id=tax.pk)
        result = get_payroll_batch_coverage(batch_id=batch.pk, state="NET_CONFIRMED")
        self.assertEqual(result["counts"]["NET_CONFIRMED"], 1)
        self.assertIsNone(result["items"][0]["next_stage"])
        self.assertNotIn("gross_amount", result["items"][0])
        self.assertNotIn("tax_amount", result["items"][0])

    def test_supplement_scope_excludes_general_roster(self):
        eligible = self._hire("SUP-01")
        self._hire("SUP-02")
        original_batch = self._batch("COVER-ORIGINAL")
        gross = confirm_payroll_gross(self._trial(original_batch, eligible).pk)
        confirm_payroll_net(gross.pk, social_input_id=self._social(eligible).pk, tax_input_id=self._tax(gross).pk)
        supplement = self._batch("COVER-SUP", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        correction = record_payroll_adjustment(
            employment_id=eligible.pk, period_month=self.month, category_code=PayrollAdjustment.Category.CORRECTION,
            amount="10", reason="历史补差确认", original_payroll_id=gross.pk, source=FeedbackSource("MANUAL", "cov-sup", "1"),
        )
        self.assertEqual(get_payroll_batch_coverage(batch_id=supplement.pk)["candidate_count"], 0)
        confirm_payroll_adjustment(correction.pk)
        result = get_payroll_batch_coverage(batch_id=supplement.pk)
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["items"][0]["employment_id"], eligible.pk)
        self.assertEqual(result["items"][0]["next_stage"]["issues"][0]["code"], "SUPPLEMENT_SELECTION")

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_http_autocommit_get_is_private_and_read_only(self):
        batch = self._batch("COVER-HTTP")
        job = self._hire("HTTP-01")
        path = f"/api/preview/payroll/batches/{batch.pk}/readiness-coverage/"
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))), patch(
            "django.db.models.query.QuerySet.select_for_update", side_effect=AssertionError("只读查询不申请行锁"),
        ):
            self.assertTrue(connection.get_autocommit())
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(path, {"q": job.employee_no, "state": "NOT_TRIED"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Cache-Control"], "no-store")
            self.assertEqual(response.json()["items"][0]["employment_id"], job.pk)
            self.assertTrue(queries.captured_queries)
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertEqual(self.client.get(path, {"state": "UNKNOWN"}).status_code, 400)
            self.assertEqual(self.client.get(path, {"page": "0"}).status_code, 400)
            self.assertEqual(self.client.get(path, REMOTE_ADDR="192.0.2.12").status_code, 404)
        self.assertFalse(PayrollRecord.objects.exists())
