"""专项来源事实的防重、任用、确认及更正回归。"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.services.special_events import confirmed_special_events, confirm_special_event, record_special_event
from apps.hr.special_event_models import SpecialEvent


class SpecialEventTests(TestCase):
    """专项事实确认后仍按原始来源和任用复核。"""

    @classmethod
    def setUpTestData(cls):
        cls.recruited = Employee.objects.create(full_name="测试被招聘员工")
        cls.recruiter = Employee.objects.create(full_name="测试招聘归属人")
        cls.first_job = cls._job(cls.recruited, 1, "FIRST", date(2026, 1, 1), date(2026, 3, 31))
        cls.second_job = cls._job(cls.recruited, 2, "SECOND", date(2026, 5, 1))
        cls.recruiter_job = cls._job(cls.recruiter, 1, "RECRUITER", date(2025, 12, 1))

    @classmethod
    def _job(cls, employee, episode, employee_no, hired_on, left_on=None):
        return Employment.objects.create(
            employee=employee, episode_no=episode, employee_no=employee_no, hired_on=hired_on, left_on=left_on,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def _recruitment(self, **overrides):
        return record_special_event(**{
            "event_type_code": SpecialEvent.Type.RECRUITMENT_MILESTONE,
            "period_month": date(2026, 2, 1), "occurred_on": date(2026, 1, 31),
            "source_system_code": "HR", "source_record_key": "hire-30", "source_version_key": "1",
            "source_reference": "达标记录 001", "recruited_employment_id": self.first_job.id,
            "recruiter_employee_id": self.recruiter.id, "milestone_days": 30,
            **overrides,
        })

    def _manual(self, **overrides):
        return record_special_event(**{
            "event_type_code": SpecialEvent.Type.MANUAL,
            "period_month": date(2026, 4, 1), "occurred_on": date(2026, 3, 31),
            "source_system_code": "MANUAL", "source_record_key": "manual-1", "source_version_key": "1",
            "beneficiary_employment_id": self.first_job.id, "event_description": "人工确认的专项扣罚事实",
            "manual_amount": "-38.15", **overrides,
        })

    def test_recruitment_logical_key_deduplicates_across_sources_but_separates_rehire(self):
        first = self._recruitment()
        self.assertEqual(first.pk, self._recruitment().pk)
        self.assertEqual(first.event_key, f"recruitment:{self.first_job.id}:30")
        self.assertEqual(confirm_special_event(first.id).status_code, RecordStatus.CONFIRMED)
        with self.assertRaises(ValidationError):
            self._recruitment(source_system_code="IMPORT", source_record_key="other-import")
        second = self._recruitment(
            source_record_key="rehire-30", occurred_on=date(2026, 5, 31), period_month=date(2026, 6, 1),
            recruited_employment_id=self.second_job.id,
        )
        self.assertNotEqual(first.event_key, second.event_key)
        self.assertIsNone(second.manual_amount)
        self.assertIsNone(second.pool_amount)

    def test_recruitment_validates_stage_occurrence_and_recruiter_beneficiary(self):
        for invalid in (
            {"milestone_days": 31}, {"occurred_on": date(2026, 4, 1)},
            {"beneficiary_employment_id": self.first_job.id}, {"recruited_employment_id": None},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self._recruitment(**invalid)
        event = self._recruitment(beneficiary_employment_id=self.recruiter_job.id)
        self.assertEqual(event.beneficiary_employment.employee_id, self.recruiter.id)

    def test_same_source_version_conflict_and_confirmed_correction_history(self):
        original = confirm_special_event(self._manual().pk)
        with self.assertRaises(ValidationError):
            self._manual(manual_amount="-10.00")
        with self.assertRaises(ValidationError):
            self._manual(source_version_key="2", supersedes_id=original.id)
        correction = {
            "source_version_key": "2", "supersedes_id": original.id,
            "correction_reason": "复核原始材料后的金额更正", "manual_amount": "-10.00",
        }
        draft = self._manual(**correction)
        self.assertEqual(draft.id, self._manual(**correction).id)
        self.assertEqual(draft.revision_no, 2)
        self.assertEqual(list(confirmed_special_events().values_list("pk", flat=True)), [original.id])
        with self.assertRaises(ValidationError):
            self._manual(**{**correction, "source_version_key": "3"})
        confirmed = confirm_special_event(draft.id)
        self.assertEqual(confirm_special_event(draft.id).confirmed_at, confirmed.confirmed_at)
        self.assertEqual(list(confirmed_special_events().values_list("pk", flat=True)), [draft.id])
        original.refresh_from_db()
        self.assertEqual(original.manual_amount, Decimal("-38.15"))
        self.assertEqual(original.status_code, RecordStatus.CONFIRMED)
        self.assertEqual(confirmed.beneficiary_employment_id, self.first_job.id)

    def test_incomplete_recruitment_requires_replacement_version_with_recruiter(self):
        incomplete = self._recruitment(recruiter_employee_id=None)
        self.assertEqual(incomplete.status_code, RecordStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_special_event(incomplete.id)
        corrected = self._recruitment(
            source_version_key="2", supersedes_id=incomplete.id, correction_reason="补录招聘归属",
        )
        with self.assertRaises(ValidationError):
            confirm_special_event(incomplete.id)
        self.assertEqual(confirm_special_event(corrected.id).status_code, RecordStatus.CONFIRMED)

    def test_manual_and_finance_keep_zero_null_and_signed_suggestion_separate(self):
        with self.assertRaises(ValidationError):
            self._manual(beneficiary_employment_id=self.second_job.id)
        with self.assertRaises(ValidationError):
            self._manual(manual_amount="-38.151")
        incomplete = self._manual(beneficiary_employment_id=None)
        self.assertEqual(incomplete.status_code, RecordStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_special_event(incomplete.id)
        finance = record_special_event(
            event_type_code=SpecialEvent.Type.FINANCE_REWARD, period_month=date(2026, 4, 1),
            occurred_on=date(2026, 3, 31), source_system_code="FINANCE", source_record_key="reward-pool",
            source_version_key="1", source_reference="到账单据 A", received_reward_amount="0.00",
            project_expense_amount="100.25",
        )
        confirmed = confirm_special_event(finance.id)
        self.assertEqual(confirmed.received_reward_amount, Decimal("0.00"))
        self.assertEqual(confirmed.project_expense_amount, Decimal("100.25"))
        self.assertIsNone(confirmed.pool_amount)
        self.assertIsNone(confirmed.beneficiary_employment_id)
