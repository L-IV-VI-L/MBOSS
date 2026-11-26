"""工资标准、社保来源及加密封装回归。"""

import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.payroll_input_models import SocialInput, WageStandard
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.hr.services.payroll_inputs import (
    confirm_social_input,
    confirm_wage_standard,
    get_confirmed_social_input,
    get_social_input_amounts,
    get_social_input_item_amounts,
    get_wage_standard_item_amount,
    get_wage_standard_segments,
    record_social_input,
    record_wage_standard,
)


KEYS = {
    "test-v1": base64.b64encode(b"1" * 32).decode("ascii"),
    "test-v2": base64.b64encode(b"2" * 32).decode("ascii"),
}


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS=KEYS)
class PayrollInputTests(TestCase):
    """验证按期间取标准和按真实账单保存社保。"""

    @classmethod
    def setUpTestData(cls):
        cls.employee = Employee.objects.create(full_name="工资样例员工")
        cls.other = Employee.objects.create(full_name="其他样例员工")
        cls.first = cls._employment(cls.employee, 1, "FIRST", date(2026, 2, 1), date(2026, 3, 10))
        cls.second = cls._employment(cls.employee, 2, "SECOND", date(2026, 3, 20))
        cls.other_job = cls._employment(cls.other, 1, "OTHER", date(2026, 1, 1))

    @classmethod
    def _employment(cls, employee, episode, employee_no, hired_on, left_on=None):
        return Employment.objects.create(
            employee=employee, episode_no=episode, employee_no=employee_no, hired_on=hired_on, left_on=left_on,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def _wage(self, **options):
        return record_wage_standard(**{
            "employee_id": self.employee.id, "employment_id": self.first.id, "valid_from": date(2026, 2, 1),
            "source_system_code": "HR", "source_record_key": "salary-signed-1", "source_version_key": "1",
            "items": [{
                "item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "987654.32",
                "attendance_policy_code": "PRORATE",
            }],
            **options,
        })

    def _social(self, **options):
        return record_social_input(**{
            "employee_id": self.employee.id, "period_month": date(2026, 3, 1),
            "source_system_code": "FINANCE", "source_record_key": "confirmed-bill", "source_version_key": "1",
            "contribution_base": "765432.10", "personal_amount": "0.00", **options,
        })

    def test_aes_authenticates_context_nonce_and_version_and_supports_rotation(self):
        payload = {"amount": "987654.32", "source": ["sample", 1]}
        kwargs = {"purpose": "test-amount", "identity": ["sample", 1]}
        first, version = seal_payroll_payload(payload, **kwargs)
        duplicate, _ = seal_payroll_payload(payload, **kwargs)
        self.assertNotEqual(first, duplicate)
        self.assertNotIn(b"987654.32", first)
        with override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v2"):
            self.assertEqual(open_payroll_payload(first, version, **kwargs), payload)
            rotated, new_version = seal_payroll_payload(payload, **kwargs)
        self.assertEqual(new_version, "test-v2")
        self.assertEqual(open_payroll_payload(rotated, new_version, **kwargs), payload)
        for cipher, key_version, context in (
            (first, "test-v2", kwargs),
            (first, version, {**kwargs, "identity": ["sample", 2]}),
            (first, version, {**kwargs, "purpose": "another-use"}),
            (first[:-1] + bytes([first[-1] ^ 1]), version, kwargs),
            (b'{"amount":"987654.32"}', version, kwargs),
        ):
            with self.subTest(context=context), self.assertRaises(ValidationError):
                open_payroll_payload(cipher, key_version, **context)
        with self.assertRaises(ValidationError):
            seal_payroll_payload({"amount": 1.2}, **kwargs)

    def test_missing_keys_fail_closed_and_roll_back_header(self):
        with override_settings(MBOSS_PAYROLL_ACTIVE_KEY=None, MBOSS_PAYROLL_KEYS={}):
            with self.assertRaises(ValidationError):
                self._wage()
            with self.assertRaises(ValidationError):
                self._social()
        self.assertFalse(WageStandard.objects.exists())
        self.assertFalse(SocialInput.objects.exists())
        item = self._wage().items.get()
        with override_settings(MBOSS_PAYROLL_KEYS={"test-v2": KEYS["test-v2"]}), self.assertRaises(ValidationError):
            get_wage_standard_item_amount(item)

    def test_wage_source_replay_and_ciphertext_is_bound_to_staff_and_item(self):
        standard = self._wage()
        self.assertEqual(self._wage().id, standard.id)
        item = standard.items.get()
        self.assertNotIn("amount", {field.name for field in item._meta.concrete_fields})
        self.assertNotIn(b"987654.32", bytes(item.amount_ciphertext))
        self.assertEqual(get_wage_standard_item_amount(item), Decimal("987654.32"))
        with self.assertRaises(ValidationError):
            self._wage(items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "1.00"}])
        with self.assertRaises(ValidationError):
            self._wage(employment_id=self.other_job.id)
        item.item_code = "OTHER"
        with self.assertRaises(ValidationError):
            get_wage_standard_item_amount(item)

    def test_midperiod_wage_explicit_replacement_preserves_predecessor_and_rehire(self):
        prior = confirm_wage_standard(self._wage().id)
        overlapping = self._wage(source_version_key="bad", valid_from=date(2026, 2, 15))
        with self.assertRaises(ValidationError):
            confirm_wage_standard(overlapping.id)
        new = confirm_wage_standard(self._wage(
            source_version_key="2", valid_from=date(2026, 2, 15), supersedes_id=prior.id, change_reason="按书面调薪日期生效",
        ).id)
        February = {
            "employee_id": self.employee.id, "employment_id": self.first.id,
            "valid_from": date(2026, 2, 1), "valid_to": date(2026, 3, 1),
        }
        segments = get_wage_standard_segments(**February)
        self.assertEqual([part.standard.id for part in segments], [prior.id, new.id])
        self.assertEqual(segments[0].valid_to, new.valid_from)
        historical_fix = confirm_wage_standard(self._wage(
            source_version_key="3", valid_to=new.valid_from, supersedes_id=prior.id, change_reason="修正前半月合同项",
        ).id)
        self.assertEqual([part.standard.id for part in get_wage_standard_segments(**February)], [historical_fix.id, new.id])
        prior.refresh_from_db()
        self.assertIsNone(prior.valid_to)
        self.assertEqual(get_wage_standard_item_amount(prior.items.get()), Decimal("987654.32"))
        with self.assertRaises(ValidationError):
            get_wage_standard_segments(**{**February, "valid_to": date(2026, 3, 12)})
        rehired = confirm_wage_standard(self._wage(
            employment_id=self.second.id, valid_from=self.second.hired_on, source_record_key="new-employment",
        ).id)
        self.assertEqual(get_wage_standard_segments(
            employee_id=self.employee.id, employment_id=self.second.id,
            valid_from=self.second.hired_on, valid_to=date(2026, 4, 1),
        )[0].standard.id, rehired.id)

    def test_social_zero_missing_and_confirmed_correction_history(self):
        draft = self._social()
        self.assertEqual(self._social().id, draft.id)
        self.assertNotIn(b"765432.10", bytes(draft.amounts_ciphertext))
        self.assertNotIn("personal_amount", {field.name for field in draft._meta.concrete_fields})
        confirmed = confirm_social_input(draft.id)
        self.assertEqual(get_social_input_amounts(confirmed).personal_amount, Decimal("0.00"))
        self.assertIsNone(get_social_input_amounts(confirmed).employer_amount)
        self.assertFalse(confirmed.items.exists())
        with self.assertRaises(ValidationError):
            self._social(personal_amount="20.00")
        revision = self._social(
            personal_amount="20.00", source_version_key="2", supersedes_id=draft.id, change_reason="财务账单复核",
        )
        lookup = {"employee_id": self.employee.id, "period_month": date(2026, 3, 1)}
        self.assertEqual(get_confirmed_social_input(**lookup).id, confirmed.id)
        confirm_social_input(revision.id)
        self.assertEqual(get_confirmed_social_input(**lookup).id, revision.id)
        self.assertEqual(get_social_input_amounts(confirmed).personal_amount, Decimal("0.00"))

    def test_social_itemized_reconciles_facts_without_deriving_rates(self):
        line = {"insurance_code": "MEDICAL", "payer_code": "PERSONAL", "amount": "345.67", "base_amount": "2000.00"}
        with self.assertRaises(ValidationError):
            self._social(detail_level_code="ITEMIZED", items=[line], personal_amount="345.68")
        incomplete = self._social(detail_level_code="ITEMIZED", items=[line], personal_amount=None)
        self.assertEqual(incomplete.status_code, RecordStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_social_input(incomplete.id)
        complete = self._social(
            detail_level_code="ITEMIZED", items=[line], personal_amount="345.67",
            source_version_key="2", supersedes_id=incomplete.id, change_reason="补录账单个人合计",
        )
        self.assertEqual(confirm_social_input(complete.id).status_code, RecordStatus.CONFIRMED)
        item = complete.items.get()
        self.assertNotIn(b"345.67", bytes(item.amounts_ciphertext))
        facts = get_social_input_item_amounts(item)
        self.assertEqual(facts.base_amount, Decimal("2000.00"))
        self.assertEqual(facts.amount, Decimal("345.67"))
        self.assertIsNone(facts.rate)


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS=KEYS)
class WageDraftConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_corrections_for_one_draft_leave_one_successor(self):
        employee = Employee.objects.create(full_name="草稿并发样本")
        data = dict(employee_id=employee.pk, valid_from=date(2026, 2, 1), source_system_code="HR",
                    source_record_key="draft-race", items=[{"item_code": "BASE", "item_name_snapshot": "基本工资",
                                                           "amount": "900", "attendance_policy_code": "PRORATE"}])
        prior = record_wage_standard(**data, source_version_key="original")
        start = Barrier(2)

        def correct(key):
            close_old_connections()
            try:
                start.wait(timeout=10)
                return record_wage_standard(**data, source_version_key=key, supersedes_id=prior.pk,
                                            change_reason="更正初稿").pk
            except ValidationError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(correct, ("correction-a", "correction-b")))
        self.assertEqual(results.count(None), 1)
        successor = WageStandard.objects.get(corrects_draft=prior)
        self.assertIn(successor.pk, results)
        self.assertEqual(WageStandard.objects.count(), 2)
        with self.assertRaises(ValidationError):
            confirm_wage_standard(prior.pk)
        self.assertEqual(confirm_wage_standard(successor.pk).status_code, RecordStatus.CONFIRMED)
