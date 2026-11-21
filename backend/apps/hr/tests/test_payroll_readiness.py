"""计薪来源检查按实际操作阶段区分阻塞，并且不修改业务记录。"""

import re
from base64 import b64encode
from datetime import date
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.hr.models import Assignment, PayrollAdjustment, PayrollBatch
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_readiness import get_payroll_readiness, list_payroll_readiness_options
from apps.hr.services.special_events import confirm_special_event, record_special_event


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="readiness-test", MBOSS_PAYROLL_KEYS={"readiness-test": b64encode(b"r" * 32).decode()})
class PayrollReadinessTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        self.assignment = AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR)
        self.job = hire_employee(full_name="工资来源检查样例", hired_on=self.month, employee_no="000042", assignment=self.assignment)
        self.batch = self._batch("READY-CHECK")

    def _batch(self, code, **kwargs):
        return create_payroll_batch(batch_code=code, period_month=self.month,
                                    business_period_start=self.month, business_period_end=self.end, **kwargs)

    def _attendance(self, *, job=None, confirmed=False, previous=None, required="20"):
        job = job or self.job
        return record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", f"attendance-{job.pk}", "2" if previous else "1"),
            unit_code="DAY", required_units=required, credited_units="0" if required == "0" else "15", confirm=confirmed,
            supersedes_id=previous.pk if previous else None, adjustment_reason="样例出勤核对" if previous else None,
        )

    def _wage(self, *, job=None, confirmed=False, start=None, end=None, policy="PRORATE", previous=None):
        job = job or self.job
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=start or job.hired_on, valid_to=end,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "600.00", "attendance_policy_code": policy}],
            source_system_code="MANUAL", source_record_key=f"wage-{job.pk}", source_version_key="2" if previous else "1",
            supersedes_id=previous.pk if previous else None, change_reason="样例工资换版" if previous else None,
        )
        return confirm_wage_standard(wage.pk) if confirmed else wage

    def _social(self, *, personal=None, confirmed=False, previous=None):
        social = record_social_input(
            employee_id=self.job.employee_id, period_month=self.month, source_system_code="FINANCE",
            source_record_key="social", source_version_key="2" if previous else "1",
            personal_amount=personal, employer_amount="20", supersedes_id=previous.pk if previous else None,
            change_reason="样例账单换版" if previous else None,
        )
        return confirm_social_input(social.pk) if confirmed else social

    def _gross(self, attendance, *, job=None, confirm=True):
        job = job or self.job
        row = prepare_payroll(batch_id=self.batch.pk, employment_id=job.pk, attendance_id=attendance.pk)
        return confirm_payroll_gross(row.pk) if confirm else row

    def _tax(self, gross, amount="0"):
        return record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint,
                                   tax_amount=amount, source=FeedbackSource("FINANCE", "tax", "1"))

    def _report(self, *, batch=None, job=None):
        result = get_payroll_readiness(batch_id=(batch or self.batch).pk, employment_id=(job or self.job).pk)
        return {stage["stage_code"]: stage for stage in result["stages"]}

    def _codes(self, stage):
        return {issue["code"] for issue in stage["issues"]}

    def test_before_trial_reports_confirmations_and_does_not_require_social_or_tax_for_gross(self):
        with CaptureQueriesContext(connection) as queries:
            report = self._report()
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertEqual(self._codes(report["TRIAL"]), {"ATTENDANCE_MISSING", "WAGE_COVERAGE_MISSING"})
        self.assertEqual(self._codes(report["GROSS"]), {"TRIAL_REQUIRED"})
        self.assertEqual(self._codes(report["NET"]), {"GROSS_REQUIRED", "SOCIAL_MISSING"})
        self.assertFalse(self.batch.records.exists())

        attendance = self._attendance()
        wage = self._wage()
        self._social()
        report = self._report()
        self.assertEqual(self._codes(report["TRIAL"]), {"ATTENDANCE_UNCONFIRMED", "WAGE_COVERAGE_PENDING"})
        self.assertIn("SOCIAL_UNCONFIRMED", self._codes(report["NET"]))
        confirm_attendance_month(attendance.pk)
        confirm_wage_standard(wage.pk)
        report = self._report()
        self.assertEqual(report["TRIAL"]["status_code"], "READY")
        self.assertEqual([(source["source_code"], source["id"]) for source in report["TRIAL"]["sources"]],
                         [("ATTENDANCE", attendance.pk), ("WAGE_STANDARD", wage.pk)])
        row = self._gross(attendance, confirm=False)
        self.assertEqual(self._report()["GROSS"]["status_code"], "READY")
        self.assertFalse(row.taxinput_entries.exists())
        self.assertIsNone(row.social_input_id)
        confirm_payroll_gross(row.pk)
        self.assertEqual(self._codes(self._report()["NET"]), {"TAX_MISSING", "SOCIAL_UNCONFIRMED"})

    def test_after_gross_matches_tax_fingerprint_and_requires_personal_social_zero_explicitly(self):
        self._wage(confirmed=True)
        gross = self._gross(self._attendance(confirmed=True))
        tax = self._tax(gross)
        employer_only = self._social(confirmed=True)
        report = self._report()
        self.assertEqual(report["GROSS"]["status_code"], "DONE")
        self.assertEqual(self._codes(report["NET"]), {"SOCIAL_PERSONAL_MISSING"})
        self.assertEqual({source["source_code"] for source in report["NET"]["sources"]}, {"TAX", "SOCIAL"})
        self._social(personal="0", previous=employer_only)
        self.assertIn("SOCIAL_PERSONAL_MISSING", self._codes(self._report()["NET"]))
        zero = employer_only.revisions.get()
        confirm_social_input(zero.pk)
        self.assertEqual(self._report()["NET"]["status_code"], "READY")
        original_fingerprint = tax.gross_fingerprint
        tax.__class__.objects.filter(pk=tax.pk).update(gross_fingerprint="f" * 64)
        self.assertEqual(self._codes(self._report()["NET"]), {"TAX_FINGERPRINT_MISMATCH"})
        tax.__class__.objects.filter(pk=tax.pk).update(gross_fingerprint=original_fingerprint)
        confirm_payroll_net(gross.pk, social_input_id=zero.pk, tax_input_id=tax.pk)
        close_payroll_batch(self.batch.pk)
        revision = self._batch("READY-CHECK", supersedes_id=self.batch.pk, change_reason="样例批次换版")
        self.assertEqual([stage["status_code"] for stage in self._report().values()], ["DONE", "DONE", "DONE"])
        self.assertNotEqual(revision.pk, self.batch.pk)

    def test_multiple_wage_segments_need_action_and_actual_gross_revalidates_frozen_trial_sources(self):
        wage = self._wage(confirmed=True)
        attendance = self._attendance(confirmed=True)
        trial = self._gross(attendance, confirm=False)
        draft = self._wage(start=date(2026, 11, 16), previous=wage)
        self.assertEqual(self._report()["GROSS"]["status_code"], "READY")
        confirm_wage_standard(draft.pk)
        self.assertEqual(self._codes(self._report()["GROSS"]), {"wage_segments_changed"})
        with self.assertRaises(ValidationError):
            confirm_payroll_gross(trial.pk)
        alternative = self._batch("READINESS-SEGMENTS")
        stages = self._report(batch=alternative)
        self.assertEqual(stages["TRIAL"]["status_code"], "ACTION_REQUIRED")
        self.assertEqual(self._codes(stages["TRIAL"]), {"wage_segment_review_required"})
        self.assertEqual(len(stages["TRIAL"]["sources"]), 3)

    def test_zero_required_units_and_unresolved_attendance_wage_policy_are_real_trial_blockers(self):
        self._wage(confirmed=True, policy="UNRESOLVED")
        self._attendance(confirmed=True, required="0")
        self.assertEqual(self._codes(self._report()["TRIAL"]),
                         {"wage_segment_zero_required", "wage_attendance_policy_unresolved"})

    def test_multi_employment_requires_explicit_social_allocation_even_when_zero(self):
        leave_employment(employment_id=self.job.pk, left_on=date(2026, 11, 10))
        later = rehire_employee(employee_id=self.job.employee_id, hired_on=date(2026, 11, 11),
                                employee_no="000043", assignment=self.assignment)
        self._wage(job=later, confirmed=True)
        attendance = self._attendance(job=later, confirmed=True)
        gross = self._gross(attendance, job=later)
        tax = self._tax(gross)
        social = self._social(personal="0", confirmed=True)
        report = self._report(job=later)
        self.assertEqual(report["NET"]["status_code"], "ACTION_REQUIRED")
        self.assertEqual(self._codes(report["NET"]), {"SOCIAL_ALLOCATION_REQUIRED"})
        confirm_payroll_net(gross.pk, social_input_id=social.pk, tax_input_id=tax.pk,
                            personal_social_amount="0", social_allocation_note="本任用个人分额明确为零")
        self.assertEqual(self._report(job=later)["NET"]["status_code"], "DONE")

    def test_supplement_only_checks_valid_history_and_options_find_exact_old_job(self):
        supplement = self._batch("READY-SUPP", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        self.assertEqual(self._codes(self._report(batch=supplement)["TRIAL"]), {"SUPPLEMENT_MISSING"})
        self._wage(confirmed=True)
        original = self._gross(self._attendance(confirmed=True))
        social = self._social(personal="0", confirmed=True)
        confirm_payroll_net(original.pk, social_input_id=social.pk, tax_input_id=self._tax(original).pk)
        negative = record_payroll_adjustment(
            employment_id=self.job.pk, period_month=self.month, category_code=PayrollAdjustment.Category.CORRECTION,
            amount="-10", reason="样例负差", source=FeedbackSource("MANUAL", "readiness-negative", "1"),
            original_payroll_id=original.pk,
        )
        confirm_payroll_adjustment(negative.pk)
        self.assertEqual(self._codes(self._report(batch=supplement)["TRIAL"]), {"SUPPLEMENT_NEGATIVE_ONLY"})
        row = record_payroll_adjustment(
            employment_id=self.job.pk, period_month=self.month, category_code=PayrollAdjustment.Category.CORRECTION,
            amount="10", reason="样例历史补差", source=FeedbackSource("MANUAL", "readiness-correction", "1"),
            original_payroll_id=original.pk,
        )
        confirm_payroll_adjustment(row.pk)
        self.assertEqual(self._codes(self._report(batch=supplement)["TRIAL"]), {"SUPPLEMENT_SELECTION"})
        self.assertEqual(list_payroll_readiness_options(batch_id=supplement.pk, query="000042")["items"],
                         [{"id": self.job.pk, "label": "工资来源检查样例 · 000042"}])

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_http_isolated_private_readiness_and_options_validate_batch_and_appointment(self):
        url = "/api/preview/payroll/source-readiness/"
        configured = settings.DATABASES["default"]["NAME"]
        params = {"batch_id": self.batch.pk, "employment_id": self.job.pk}
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            result = self.client.get(url, params)
            self.assertEqual(result.status_code, 200)
            self.assertIn("no-store", result["Cache-Control"])
            self.assertEqual(result.json()["employment_id"], self.job.pk)
            self.assertNotIn("gross_amount", result.content.decode())
            options = self.client.get(url + "options/", {"batch_id": self.batch.pk, "q": "000042"})
            self.assertEqual(options.json()["items"][0]["id"], self.job.pk)
            self.assertEqual(self.client.get(url, {"batch_id": self.batch.pk}).status_code, 400)
            self.assertEqual(self.client.get(url, params, REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_isolated"):
            self.assertEqual(self.client.get(url, params).status_code, 404)


@override_settings(
    MBOSS_PAYROLL_ACTIVE_KEY="readiness-test",
    MBOSS_PAYROLL_KEYS={"readiness-test": b64encode(b"r" * 32).decode()},
    ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
)
class PayrollReadinessAutocommitTests(TransactionTestCase):
    def test_special_event_in_payroll_draft_is_read_only_and_tracks_confirmed_corrections(self):
        month = date(2026, 11, 1)
        job = hire_employee(
            full_name="专项来源核对样例", hired_on=month, employee_no="SPECIAL-READY",
            assignment=AssignmentDetails(None, "运营", Assignment.EmploymentType.REGULAR),
        )
        batch = create_payroll_batch(
            batch_code="SPECIAL-READY", period_month=month, business_period_start=month, business_period_end=date(2026, 12, 1),
        )
        attendance = record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=month,
            source=AttendanceSource("MANUAL", "special-ready", "1"), unit_code="DAY",
            required_units="20", credited_units="15", confirm=True,
        )
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=month,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "600.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="special-ready", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        facts = {
            "event_type_code": "MANUAL", "period_month": month, "occurred_on": month,
            "beneficiary_employment_id": job.pk, "source_system_code": "MANUAL",
            "source_record_key": "special-ready-event", "event_description": "专项发放依据",
        }
        event = confirm_special_event(record_special_event(**facts, manual_amount="18", source_version_key="1").pk)
        adjustment = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=job.pk, period_month=month, category_code="REWARD", amount="16",
            reason="确认的专项奖扣", source=None, special_event_id=event.pk,
        ).pk)
        trial = prepare_payroll(
            batch_id=batch.pk, employment_id=job.pk, attendance_id=attendance.pk, adjustment_ids=[adjustment.pk],
        )
        correction = record_special_event(
            **facts, manual_amount="28", source_version_key="2", supersedes_id=event.pk, correction_reason="专项来源复核更正",
        )
        configured = settings.DATABASES["default"]["NAME"]
        params = {"batch_id": batch.pk, "employment_id": job.pk}
        self.assertTrue(connection.get_autocommit())
        self.assertFalse(connection.in_atomic_block)

        # 即使数据库不实现行锁，也验证 GET 不曾请求 SELECT FOR UPDATE。
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))), patch(
            "django.db.models.query.QuerySet.select_for_update", side_effect=AssertionError("只读检查不应申请行锁"),
        ):
            with CaptureQueriesContext(connection) as queries:
                result = self.client.get("/api/preview/payroll/source-readiness/", params)
            self.assertEqual(result.status_code, 200)
            self.assertTrue(queries.captured_queries)
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            gross = next(stage for stage in result.json()["stages"] if stage["stage_code"] == "GROSS")
            self.assertEqual(gross["status_code"], "READY")
            self.assertTrue(connection.get_autocommit())
        confirm_special_event(correction.pk)
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            result = self.client.get("/api/preview/payroll/source-readiness/", params)
        self.assertEqual(result.status_code, 200)
        gross = next(stage for stage in result.json()["stages"] if stage["stage_code"] == "GROSS")
        self.assertEqual(gross["status_code"], "BLOCKED")
        self.assertIn("来源已有已确认更正", gross["issues"][0]["message"])
        with self.assertRaisesMessage(ValidationError, "来源已有已确认更正"):
            confirm_payroll_gross(trial.pk)
        trial.refresh_from_db()
        self.assertIsNone(trial.gross_confirmed_at)
