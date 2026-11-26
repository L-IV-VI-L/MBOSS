"""项目业务事务的范围、防重、实播与版本回归用例。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.services.operations import (
    confirm_live_participant,
    confirm_live_session,
    confirm_monthly_metric,
    discard_live_session_revision,
    monthly_refund_rate,
    record_live_participant,
    record_live_session,
    record_monthly_metric,
    record_project_member,
    revise_live_participant,
    revise_live_session,
)


class ProjectOperationsTests(TestCase):
    """覆盖正常业务入口，以及误关联、重试和来源更正。"""

    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 11, 1)
        cls.started_at = datetime(2026, 11, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.department = Department.objects.create(code="operations", name="运营")
        cls.client_record = Client.objects.create(
            client_code="C2026110001",
            code_month=cls.month,
            sequence_no=1,
            create_request_key="fixture-client",
            create_request_fingerprint="a" * 64,
            name="测试客户",
        )
        cls.project = cls._create_project(1)
        cls.other_project = cls._create_project(2)
        cls.project_version = ProjectVersion.objects.create(
            project=cls.project,
            revision_no=1,
            effective_from_at=cls.started_at - timedelta(days=2),
            department=cls.department,
            department_name_snapshot=cls.department.name,
            project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING,
            recorded_at=timezone.now(),
        )
        cls.room1 = cls._create_room(1, cls.project)
        cls.room2 = cls._create_room(2, cls.project)
        cls.other_room = cls._create_room(3, cls.other_project)
        cls.employee = Employee.objects.create(full_name="测试员工甲")
        cls.second_employee = Employee.objects.create(full_name="测试员工乙")

    @classmethod
    def _create_project(cls, number):
        return Project.objects.create(
            client=cls.client_record,
            project_code=f"P202611{number:04d}",
            code_month=cls.month,
            sequence_no=number,
            create_request_key=f"fixture-project-{number}",
            create_request_fingerprint="b" * 64,
            name=f"测试品牌{number}",
            department=cls.department,
            starts_on=cls.month,
        )

    @classmethod
    def _create_room(cls, number, project):
        room = LiveRoom.objects.create(room_code=str(number), name=f"直播间{number}")
        return ProjectRoom.objects.create(
            project=project,
            room=room,
            valid_from=cls.month,
            status_code=ConfirmationStatus.CONFIRMED,
            confirmed_at=timezone.now(),
        )

    def _host(self, room, employee=None):
        return record_project_member(
            project_id=self.project.id,
            employee_id=(employee or self.employee).id,
            role_code="HOST",
            project_room_id=room.id,
            valid_from=self.month,
        )

    def test_role_scope_allows_same_host_in_two_rooms_and_checks_brand(self):
        first = self._host(self.room1)
        self.assertEqual(self._host(self.room1).pk, first.pk)
        self.assertNotEqual(self._host(self.room2).pk, first.pk)
        with self.assertRaises(ValidationError):
            self._host(self.other_room)
        with self.assertRaises(ValidationError):
            record_project_member(
                project_id=self.project.id,
                employee_id=self.employee.id,
                role_code="HOST",
                project_room_id=self.room1.id,
                valid_from=self.month + timedelta(days=1),
            )

        manager = {
            "project_id": self.project.id,
            "employee_id": self.employee.id,
            "role_code": "MANAGER",
            "valid_from": self.month,
        }
        assignment = record_project_member(**manager)
        self.assertIsNone(assignment.project_room_id)
        self.assertEqual(record_project_member(**manager).pk, assignment.pk)
        with self.assertRaises(ValidationError):
            record_project_member(**manager, project_room_id=self.room1.id)

    def test_actual_session_keeps_unmapped_participation_pending(self):
        host = self._host(self.room1)
        other = self._host(self.room2)
        session = record_live_session(
            project_room_id=self.room1.id,
            session_key="session-1",
            actual_start_at=self.started_at,
        )
        participant = record_live_participant(
            session_id=session.id,
            employee_id=self.employee.id,
            role_code="HOST",
            joined_at=self.started_at,
        )
        self.assertEqual(participant.status_code, ConfirmationStatus.INCOMPLETE)
        with self.assertRaises(ValidationError):
            confirm_live_session(session.id)
        session = confirm_live_session(
            session.id,
            actual_end_at=self.started_at + timedelta(hours=2),
            business_date=self.started_at.date(),
        )
        self.assertEqual(session.project_version_id, self.project_version.id)
        self.assertEqual(session.duration_seconds, 7200)
        end = self.started_at + timedelta(hours=1)
        with self.assertRaises(ValidationError):
            confirm_live_participant(participant.id, member_id=other.id, left_at=end)
        participant = confirm_live_participant(participant.id, member_id=host.id, left_at=end)
        self.assertEqual(participant.duration_seconds, 3600)
        self.assertIsNone(participant.performance_share)
        with self.assertRaises(ValidationError):
            record_live_participant(
                session_id=session.id,
                employee_id=self.employee.id,
                role_code="HOST",
                member_id=host.id,
                joined_at=self.started_at + timedelta(minutes=30),
                left_at=session.actual_end_at,
            )

    def test_session_revision_preserves_the_original_and_switches_only_when_confirmed(self):
        end = self.started_at + timedelta(hours=2)
        original = confirm_live_session(record_live_session(
            project_room_id=self.room1.pk, session_key="actual-correction", actual_start_at=self.started_at,
            actual_end_at=end, business_date=self.started_at.date(),
        ).pk)
        member = self._host(self.room1)
        participant = confirm_live_participant(record_live_participant(
            session_id=original.pk, member_id=member.pk, employee_id=member.employee_id, role_code=member.role_code,
            joined_at=self.started_at, left_at=end,
        ).pk)
        new_day = original.business_date + timedelta(days=1)
        values = dict(actual_start_at=self.started_at, actual_end_at=end + timedelta(hours=1),
                      business_date=new_day, correction_reason="复核下播时刻及业务日")
        draft = revise_live_session(original.pk, **values)
        self.assertEqual(draft.status_code, ConfirmationStatus.DRAFT)
        self.assertEqual(revise_live_session(original.pk, **values).pk, draft.pk)
        self.assertTrue(with_current_live_sessions(LiveSession.objects.filter(pk=original.pk)).exists())
        self.assertTrue(with_current_live_participants(LiveParticipant.objects.filter(pk=participant.pk)).exists())
        with self.assertRaises(ValidationError):
            revise_live_session(original.pk, **{**values, "correction_reason": "另一份更正"})
        first_draft_id = draft.pk
        discard_live_session_revision(first_draft_id)
        self.assertFalse(LiveSession.objects.filter(pk=first_draft_id).exists())
        draft = revise_live_session(original.pk, **values)
        self.assertEqual(confirm_live_session(draft.pk).duration_seconds, 10800)
        with self.assertRaises(ValidationError):
            discard_live_session_revision(draft.pk)
        self.assertFalse(with_current_live_sessions(LiveSession.objects.filter(business_date=original.business_date)).exists())
        self.assertEqual(with_current_live_sessions(LiveSession.objects.filter(business_date=new_day)).get(), draft)
        self.assertFalse(with_current_live_participants(LiveParticipant.objects.filter(pk=participant.pk)).exists())
        original.refresh_from_db()
        participant.refresh_from_db()
        self.assertEqual((original.actual_end_at, participant.left_at, participant.session_id), (end, end, original.pk))
        self.assertEqual(confirm_live_session(original.pk).pk, original.pk)

    def test_participant_revision_changes_employee_without_consuming_its_old_host_share(self):
        end = self.started_at + timedelta(hours=2)
        original = confirm_live_session(record_live_session(
            project_room_id=self.room1.pk, session_key="participant-correction", actual_start_at=self.started_at,
            actual_end_at=end, business_date=self.started_at.date(),
        ).pk)
        first, second = self._host(self.room1), self._host(self.room1, self.second_employee)
        initial = confirm_live_participant(record_live_participant(
            session_id=original.pk, member_id=first.pk, employee_id=first.employee_id, role_code=first.role_code,
            joined_at=self.started_at, left_at=end, performance_share="0.8",
        ).pk)
        new_values = dict(member_id=second.pk, joined_at=self.started_at, left_at=end,
                          performance_share="0.8", correction_reason="复核实际主播")
        draft = revise_live_participant(initial.pk, **new_values)
        self.assertEqual(revise_live_participant(initial.pk, **new_values).pk, draft.pk)
        self.assertEqual(with_current_live_participants(original.participants.all()).get().pk, initial.pk)
        self.assertEqual(confirm_live_participant(draft.pk).employee_id, second.employee_id)
        self.assertEqual(with_current_live_participants(original.participants.all()).get().pk, draft.pk)
        self.assertEqual(original.participants.get(pk=initial.pk).employee_id, first.employee_id)
        self.assertTrue(with_current_live_sessions(LiveSession.objects.filter(pk=original.pk)).exists())

    def test_overlapping_host_shares_are_checked_without_default_allocation(self):
        first = self._host(self.room1)
        second = self._host(self.room1, self.second_employee)
        end = self.started_at + timedelta(hours=2)
        session = record_live_session(
            project_room_id=self.room1.id,
            session_key="session-2",
            actual_start_at=self.started_at,
            actual_end_at=end,
            business_date=self.started_at.date(),
        )
        confirm_live_session(session.id)
        participants = [
            record_live_participant(
                session_id=session.id,
                employee_id=member.employee_id,
                role_code=member.role_code,
                member_id=member.id,
                joined_at=self.started_at,
                left_at=end,
                performance_share=share,
            )
            for member, share in ((first, "0.6"), (second, "0.5"))
        ]
        confirm_live_participant(participants[0].pk)
        with self.assertRaises(ValidationError):
            confirm_live_participant(participants[1].pk)
        recorded = confirm_live_participant(participants[1].pk, performance_share="0.3")
        self.assertEqual(recorded.performance_share, Decimal("0.3"))

    def test_monthly_rate_reads_the_confirmed_pair_and_preserves_legacy_retries(self):
        for gmv, gsv, expected in (("100", "80", "0.20000000"), ("100", "0", "1.00000000"),
                                   ("100", "100", "0.00000000"), ("3", "2", "0.33333333"),
                                   ("200000000", "199999999", "0.00000001"),
                                   ("1000000000000120.000001", "599999995000072.000000", "0.40000000")):
            with self.subTest(gmv=gmv, gsv=gsv):
                self.assertEqual(monthly_refund_rate(Decimal(gmv), Decimal(gsv), "月账单"), Decimal(expected))
        for gmv, gsv, note in ((0, 0, "依据"), (None, 0, "依据"), (1, None, "依据"),
                               (1, 2, "依据"), (1, -1, "依据"), (10, 2, " ")):
            self.assertIsNone(monthly_refund_rate(gmv, gsv, note))
        inputs = dict(project_id=self.project.pk, project_version_id=self.project_version.pk,
                      period_month=self.month, source_system_code="MANUAL", source_record_key="statement-nov",
                      source_version_key="1", source_line_key="ROOT", live_duration_seconds=0,
                      total_gmv="100", final_gsv="80", gsv_confirmation_note="11 月品牌对账单", input_manifest={})
        first = confirm_monthly_metric(record_monthly_metric(**inputs).pk)
        self.assertEqual(first.implied_refund_rate, Decimal("0.2"))
        type(first).objects.filter(pk=first.pk).update(implied_refund_rate=None)
        self.assertEqual(record_monthly_metric(**inputs).pk, first.pk)
        first.refresh_from_db()
        self.assertIsNone(first.implied_refund_rate)
        with self.assertRaises(ValidationError):
            record_monthly_metric(**(inputs | {"final_gsv": "81"}))
        with self.assertRaises(ValidationError):
            record_monthly_metric(**(inputs | {"source_version_key": "2", "implied_refund_rate": "0.40"}))
        revised = confirm_monthly_metric(record_monthly_metric(**(inputs | {"source_version_key": "2", "final_gsv": "60"})).pk)
        self.assertEqual((revised.supersedes_id, revised.implied_refund_rate), (first.pk, Decimal("0.4")))

    def test_monthly_metric_preserves_missing_and_zero_and_rejects_stale_branch(self):
        data = {
            "project_id": self.project.id,
            "project_version_id": self.project_version.id,
            "period_month": self.month,
            "source_system_code": "MANUAL",
            "source_record_key": "monthly-source",
            "source_line_key": "ROOT",
            "live_duration_seconds": 0,
            "input_manifest": {"selected": [], "basis": "manual-source"},
            "total_gmv": "12.000001",
        }
        original = record_monthly_metric(**data, source_version_key="1")
        self.assertEqual(record_monthly_metric(**data, source_version_key="1").pk, original.pk)
        with self.assertRaises(ValidationError):
            record_monthly_metric(**data, source_version_key="1", final_gsv="0")
        confirm_monthly_metric(original.pk)
        stale = record_monthly_metric(**data, source_version_key="2", final_gsv="1")
        chosen = record_monthly_metric(**data, source_version_key="3", final_gsv="0")
        chosen = confirm_monthly_metric(chosen.pk)
        self.assertEqual(chosen.supersedes_id, original.pk)
        self.assertEqual(chosen.final_gsv, Decimal("0"))
        self.assertIsNone(chosen.implied_refund_rate)
        original.refresh_from_db()
        self.assertEqual(original.total_gmv, Decimal("12.000001"))
        self.assertIsNone(original.final_gsv)
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(stale.pk)

