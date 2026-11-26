"""项目违规事实与员工责任的确认、范围与修订。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
    revise_live_session,
)
from apps.pm.services.violations import (
    confirm_violation, confirm_violation_party, record_violation, record_violation_party, violation_live_evidence_is_current,
)


class ViolationServicesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        month = date(2026, 11, 1)
        start = datetime(2026, 11, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
        end = start + timedelta(hours=1)
        cls.occurred_at = start + timedelta(minutes=10)
        department = Department.objects.create(code="violation", name="测试运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=month, sequence_no=1, create_request_key="v-client",
            create_request_fingerprint="a" * 64, name="示例客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=month, sequence_no=1, create_request_key="v-project",
            create_request_fingerprint="b" * 64, name="示例项目", department=department, starts_on=month,
        )
        ProjectVersion.objects.create(
            project=cls.project, revision_no=1, effective_from_at=start - timedelta(days=1), department=department,
            department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        room = ProjectRoom.objects.create(
            project=cls.project, room=LiveRoom.objects.create(room_code="17", name="样例直播间"),
            valid_from=month, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.session = confirm_live_session(record_live_session(
            project_room_id=room.pk, session_key="violation-session", actual_start_at=start, actual_end_at=end,
            business_date=cls.occurred_at.date(),
        ).pk)
        cls.employee = Employee.objects.create(full_name="示例责任人")
        cls.unrelated = Employee.objects.create(full_name="无已确认归属")
        cls.member = record_project_member(
            project_id=cls.project.pk, project_room_id=room.pk, employee_id=cls.employee.pk, role_code="HOST", valid_from=month,
        )
        cls.participant = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=cls.employee.pk, role_code="HOST", member_id=cls.member.pk,
            joined_at=start, left_at=end, performance_share="1",
        ).pk)

    def _record(self, **changes):
        return record_violation(**{
            "project_id": self.project.pk, "session_id": self.session.pk, "occurred_at": self.occurred_at,
            "level_code": 6, "source_record_key": "notice", "source_version_key": "v1", "description": "人工复核的通知原文",
            **changes,
        })

    def test_manual_count_is_versioned_and_legacy_count_remains_unknown(self):
        old = confirm_violation(self._record().pk)
        self.assertIsNone(old.occurrence_count)
        self.assertEqual(self._record().pk, old.pk)
        revision = self._record(occurrence_count=3, source_version_key="v2", supersedes_id=old.pk,
                                correction_reason="按平台通知核实共三次")
        self.assertEqual(confirm_violation(revision.pk).occurrence_count, 3)
        old.refresh_from_db()
        self.assertIsNone(old.occurrence_count)
        with self.assertRaises(ValidationError):
            self._record(occurrence_count=4, source_version_key="v2", supersedes_id=old.pk,
                         correction_reason="按平台通知核实共三次")
        for invalid in (0, -1, True, "2", 2**31):
            with self.assertRaises(ValidationError):
                self._record(occurrence_count=invalid, source_record_key="invalid")

    def test_violation_replay_preserves_version_without_applying_level_policy(self):
        violation = self._record()
        self.assertEqual(self._record().pk, violation.pk)
        confirmed = confirm_violation(violation.pk)
        self.assertEqual(confirmed.level_code, "6")
        self.assertIsNone(confirmed.action_code)
        self.assertFalse(confirmed.parties.exists())
        with self.assertRaises(ValidationError):
            self._record(level_code="1")
        amended = confirm_violation(self._record(
            level_code="1", source_version_key="v2", supersedes_id=violation.pk, correction_reason="核对平台分级",
        ).pk)
        self.assertEqual((amended.revision_no, amended.supersedes_id), (2, violation.pk))
        confirmed.refresh_from_db()
        self.assertEqual(confirmed.level_code, "6")

    def test_new_responsibility_cannot_reuse_a_replaced_session(self):
        violation = confirm_violation(self._record().pk)
        fields = dict(violation_id=violation.pk, employee_id=self.employee.pk, live_participant_id=self.participant.pk,
                      responsibility_code="PRIMARY", responsibility_note="平台通知的实际参与")
        party = confirm_violation_party(record_violation_party(**fields).pk)
        draft = revise_live_session(
            self.session.pk, actual_start_at=self.session.actual_start_at,
            actual_end_at=self.session.actual_end_at + timedelta(minutes=20), business_date=self.session.business_date,
            correction_reason="复核原场次结束时刻",
        )
        self.assertTrue(violation_live_evidence_is_current(party))
        confirm_live_session(draft.pk)
        self.assertFalse(violation_live_evidence_is_current(party))
        self.assertEqual(self._record().pk, violation.pk)
        self.assertEqual(record_violation_party(**fields).pk, party.pk)
        with self.assertRaisesMessage(ValidationError, "所引实播已有确认更正"):
            record_violation_party(**{**fields, "responsibility_note": "再次确认历史事实"})
        self.assertEqual(confirm_violation_party(party.pk).live_participant_id, self.participant.pk)

    def test_party_needs_actual_membership_and_keeps_deduction_as_review(self):
        violation = confirm_violation(self._record().pk)
        pending = record_violation_party(
            violation_id=violation.pk, employee_id=self.unrelated.pk, responsibility_code="PRIMARY",
            responsibility_note="等待业务归属核对",
        )
        self.assertEqual(pending.status_code, ConfirmationStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_violation_party(pending.pk)
        with self.assertRaises(ValidationError):
            record_violation_party(
                violation_id=violation.pk, employee_id=self.unrelated.pk, live_participant_id=self.participant.pk,
                responsibility_code="PRIMARY",
            )
        fields = {"violation_id": violation.pk, "employee_id": self.employee.pk, "live_participant_id": self.participant.pk}
        party = record_violation_party(
            **fields, responsibility_code="PRIMARY", responsibility_note="已确认实播记录及平台通知",
            hr_effect_code="PERFORMANCE_REVIEW", proposed_deduction_amount="10.50",
        )
        party = confirm_violation_party(party.pk)
        self.assertEqual(party.member_id, self.member.pk)
        self.assertEqual(party.proposed_deduction_amount, Decimal("10.50"))
        self.assertEqual(party.hr_effect_code, "PERFORMANCE_REVIEW")
        corrected = record_violation_party(
            **fields, responsibility_code="NONE", responsibility_note="复核后未发现个人责任",
            hr_effect_code="NONE", supersedes_id=party.pk, correction_reason="复核平台原件",
        )
        corrected = confirm_violation_party(corrected.pk)
        self.assertEqual((corrected.revision_no, corrected.supersedes_id), (2, party.pk))
        self.assertIsNone(corrected.proposed_deduction_amount)
