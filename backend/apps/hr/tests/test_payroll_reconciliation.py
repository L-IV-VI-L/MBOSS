"""验证批次核对的实际状态、冻结金额、前版比较和隔离入口。"""

import re
from base64 import b64encode
from datetime import date
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.payroll_models import TaxInput
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, open_pending_payroll, prepare_payroll, record_payment_feedback, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_reconciliation import get_payroll_batch_reconciliation
from apps.org.models import Department


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="reconcile-test", MBOSS_PAYROLL_KEYS={"reconcile-test": b64encode(b"r" * 32).decode()})
class PayrollReconciliationTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    def setUp(self):
        self.department = Department.objects.create(code="CHECK", name="工资核对部门")
        self.batch = self._batch("RECONCILE-202611")

    def _batch(self, code, *, previous=None, kind=PayrollBatch.Kind.REGULAR):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, batch_kind_code=kind, supersedes_id=previous.pk if previous else None,
                                    change_reason="按确认依据核对新版" if previous else "")

    def _person(self, number, wage_amount):
        job = hire_employee(full_name=f"工资核对样例 {number}", employee_no=number, hired_on=self.month,
                            assignment=AssignmentDetails(self.department.pk, "运营", Assignment.EmploymentType.REGULAR))
        wage = record_wage_standard(
            employee_id=job.employee_id, employment_id=job.pk, valid_from=self.month,
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": wage_amount, "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key=f"reconcile-wage-{number}", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=self.month,
            source=AttendanceSource("MANUAL", f"reconcile-attendance-{number}", "1"),
            unit_code="DAY", required_units="20", credited_units="20",
        ).pk)
        return job, attendance

    def _draft(self, job, attendance, *, batch=None, **kwargs):
        return prepare_payroll(batch_id=(batch or self.batch).pk, employment_id=job.pk, attendance_id=attendance.pk, **kwargs)

    def _tax(self, row, amount="0.00", *, previous=None):
        return record_tax_feedback(payroll_id=row.pk, gross_fingerprint=row.gross_fingerprint, tax_amount=amount,
                                   source=FeedbackSource("FINANCE", f"reconcile-tax-{row.pk}", "2" if previous else "1"),
                                   supersedes_id=previous.pk if previous else None, correction_reason="财务核对更正" if previous else "")

    def _social(self, job, personal):
        return confirm_social_input(record_social_input(
            employee_id=job.employee_id, period_month=self.month, source_system_code="FINANCE",
            source_record_key=f"reconcile-social-{job.pk}", source_version_key="1", personal_amount=personal, employer_amount="0",
        ).pk)

    def _net(self, row, tax, social):
        return confirm_payroll_net(row.pk, social_input_id=social.pk, tax_input_id=tax.pk)

    def _payment(self, row, status, revision, *, amount=None, previous=None):
        return record_payment_feedback(
            payroll_id=row.pk, payment_status_code=status, occurred_at=timezone.now(), payment_amount=amount,
            source=FeedbackSource("FINANCE", f"reconcile-payment-{row.pk}", str(revision)),
            supersedes_id=previous.pk if previous else None, correction_reason="实际付款回执更新" if previous else "",
        )

    def _summary(self, batch=None):
        return get_payroll_batch_reconciliation(batch_id=(batch or self.batch).pk)

    def test_progress_and_frozen_subtotals_distinguish_missing_zero_and_late_feedback(self):
        self.assertEqual(self._summary()["currency_totals"], [])
        job, attendance = self._person("CHECK01", "100.10")
        other, _ = self._person("CHECK02", "200.20")
        draft = self._draft(job, attendance)
        incomplete = open_pending_payroll(batch_id=self.batch.pk, employee_id=other.employee_id)
        trial = self._summary()
        self.assertEqual((trial["record_count"], trial["pending_gross_count"], trial["pending_tax_count"]), (2, 2, 0))
        self.assertEqual(trial["currency_totals"][0]["gross"], {"amount": None, "count": 0, "complete": False})

        row = confirm_payroll_gross(draft.pk)
        frozen = self._summary()
        self.assertEqual((frozen["pending_gross_count"], frozen["pending_tax_count"], frozen["pending_net_count"]), (1, 1, 0))
        self.assertEqual(frozen["currency_totals"][0]["gross"], {"amount": "100.10", "count": 1, "complete": False})
        self.assertIsNone(frozen["currency_totals"][0]["tax"]["amount"])
        tax = self._tax(row)
        received = self._summary()
        self.assertEqual((received["pending_tax_count"], received["pending_net_count"], received["confirmed_net_count"]), (0, 1, 0))
        self.assertEqual(received["currency_totals"][0]["tax"], {"amount": "0.00", "count": 1, "complete": False})
        self.assertIsNone(received["currency_totals"][0]["net"]["amount"])

        self._net(row, tax, self._social(job, "100.10"))
        self._tax(row, "9.99", previous=tax)
        self.assertEqual(self._summary()["payment_counts"]["none"], 1)
        first_feedback = self._payment(row, "RECEIVED", 1)
        self.assertEqual(self._summary()["payment_counts"]["received"], 1)
        second_feedback = self._payment(row, "SUBMITTED", 2, previous=first_feedback)
        self.assertEqual(self._summary()["payment_counts"]["submitted"], 1)
        third_feedback = self._payment(row, "FAILED", 3, previous=second_feedback)
        self.assertEqual(self._summary()["payment_counts"]["failed"], 1)
        self._payment(row, "PAID", 4, amount="0.00", previous=third_feedback)
        PayrollRecord.objects.filter(pk=incomplete.pk).update(status_code=RecordStatus.VOID)

        paid = self._summary()
        self.assertEqual((paid["record_count"], paid["void_record_count"], paid["pending_gross_count"], paid["confirmed_net_count"]), (2, 1, 0, 1))
        self.assertEqual(paid["payment_counts"], {"none": 0, "received": 0, "submitted": 0, "paid": 1, "failed": 0})
        totals = paid["currency_totals"][0]
        self.assertEqual(totals["record_count"], 1)
        for stage in ("tax", "net", "paid"):
            self.assertEqual(totals[stage], {"amount": "0.00", "count": 1, "complete": True})

    def test_latest_confirmed_tax_must_match_fingerprint_without_falling_back(self):
        job, attendance = self._person("CHECK01", "100.01")
        row = confirm_payroll_gross(self._draft(job, attendance).pk)
        prior = self._tax(row, "4.01")
        latest = self._tax(row, "5.01", previous=prior)
        # 直接模拟存量错误，正常财务登记入口会在写入前校验指纹。
        TaxInput.objects.filter(pk=latest.pk).update(gross_fingerprint="f" * 64)
        pending = self._summary()
        self.assertEqual((pending["pending_tax_count"], pending["pending_net_count"]), (1, 0))
        self.assertEqual(pending["currency_totals"][0]["tax"], {"amount": None, "count": 0, "complete": False})

    def test_prior_delta_requires_same_currency_and_full_stage_and_excludes_supplement(self):
        job, attendance = self._person("CHECK01", "100.01")
        other, other_attendance = self._person("CHECK02", "50.05")
        original = confirm_payroll_gross(self._draft(job, attendance).pk)
        social = self._social(job, "2.00")
        self._net(original, self._tax(original, "1.00"), social)
        close_payroll_batch(self.batch.pk)
        revised = self._batch(self.batch.batch_code, previous=self.batch)
        reward = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=job.pk, period_month=self.month, category_code="REWARD", amount="2.03", reason="核定更正",
            source=FeedbackSource("MANUAL", "reconcile-reward", "1"),
        ).pk)
        new = confirm_payroll_gross(self._draft(job, attendance, batch=revised, adjustment_ids=[reward.pk]).pk)
        second = self._draft(other, other_attendance, batch=revised)
        supplemental = self._batch("SUPPLEMENT-202611", kind=PayrollBatch.Kind.SUPPLEMENT)
        supplement_adjustment = confirm_payroll_adjustment(record_payroll_adjustment(
            employment_id=job.pk, period_month=self.month, category_code="CORRECTION", amount="18.20", reason="单独补差",
            source=FeedbackSource("MANUAL", "reconcile-supplement", "1"), original_payroll_id=original.pk,
        ).pk)
        separate = prepare_payroll(batch_id=supplemental.pk, employment_id=job.pk, adjustment_ids=[supplement_adjustment.pk])
        confirm_payroll_gross(separate.pk)

        partial = self._summary(revised)
        self.assertEqual((partial["record_count"], partial["prior"]["batch_id"], partial["prior"]["record_count_delta"]), (2, self.batch.pk, 1))
        cny = partial["prior"]["currency_differences"][0]
        self.assertEqual(cny["previous_gross"], {"amount": "100.01", "count": 1, "complete": True})
        self.assertIsNone(cny["gross_delta"])
        self.assertIsNone(cny["net_delta"])
        self.assertIsNone(self._summary(supplemental)["prior"])
        self.assertEqual(self._summary(supplemental)["currency_totals"][0]["gross"]["amount"], "18.20")

        confirm_payroll_gross(second.pk)
        complete_gross = self._summary(revised)["prior"]["currency_differences"][0]
        self.assertEqual(complete_gross["gross_delta"], "52.08")
        self.assertIsNone(complete_gross["net_delta"])
        self._net(new, self._tax(new, "1.00"), social)
        second.refresh_from_db()
        self._net(second, self._tax(second, "0"), self._social(other, "0"))
        complete = self._summary(revised)
        self.assertEqual(complete["prior"]["currency_differences"][0]["net_delta"], "52.08")
        self.assertEqual(complete["currency_totals"][0]["net"]["amount"], "149.09")
        historical = self._summary(self.batch)
        self.assertFalse(historical["current"])
        self.assertEqual(historical["batch_revision"], 1)
        self.assertEqual(historical["currency_totals"][0]["net"]["amount"], "97.01")

    def test_disjoint_stored_currencies_do_not_produce_a_difference(self):
        job, attendance = self._person("CHECK01", "100.01")
        confirm_payroll_gross(self._draft(job, attendance).pk)
        revised = self._batch(self.batch.batch_code, previous=self.batch)
        draft = self._draft(job, attendance, batch=revised)
        # 在冻结前模拟另一币种的历史导入记录，核对分币种统计边界。
        PayrollRecord.objects.filter(pk=draft.pk).update(currency_code="USD")
        confirm_payroll_gross(draft.pk)
        data = self._summary(revised)
        self.assertEqual([row["currency_code"] for row in data["currency_totals"]], ["USD"])
        by_currency = {row["currency_code"]: row for row in data["prior"]["currency_differences"]}
        self.assertEqual(set(by_currency), {"CNY", "USD"})
        self.assertEqual((by_currency["CNY"]["record_count_delta"], by_currency["USD"]["record_count_delta"]), (-1, 1))
        self.assertTrue(all(row["gross_delta"] is None and row["net_delta"] is None for row in by_currency.values()))

    @override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_requires_exact_batch_and_isolation_and_disables_caching(self):
        url = f"/api/preview/payroll/batches/{self.batch.pk}/reconciliation/"
        database_name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(database_name))):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.json(), self._summary())
            self.assertEqual(self.client.get(url, {"period_month": self.month.isoformat()}).status_code, 400)
            self.assertEqual(self.client.get("/api/preview/payroll/batches/99999999/reconciliation/").status_code, 400)
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.12").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_not_an_isolated_test_database"):
            self.assertEqual(self.client.get(url).status_code, 404)
