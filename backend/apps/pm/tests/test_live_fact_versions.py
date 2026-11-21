"""验证实播版本迁移、当前选择和历史物理引用。"""

from datetime import date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.apps import apps as runtime_apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions


FIRST_DAY = date(2026, 11, 30)
NEXT_DAY = date(2026, 12, 1)
START = datetime(2026, 11, 30, 22, tzinfo=ZoneInfo("Asia/Shanghai"))
END = START + timedelta(hours=4)


def _fixture(apps):
    """让相同业务事实能分别用迁移前后模型建立。"""
    department = apps.get_model("org", "Department").objects.create(code="LIVEV", name="实播版本测试部")
    client = apps.get_model("pm", "Client").objects.create(
        client_code="C2026119501", code_month=FIRST_DAY.replace(day=1), sequence_no=9501,
        create_request_key="live-version-client", create_request_fingerprint="a" * 64, name="实播版本客户",
    )
    project = apps.get_model("pm", "Project").objects.create(
        client=client, project_code="P2026119501", code_month=FIRST_DAY.replace(day=1), sequence_no=9501,
        create_request_key="live-version-project", create_request_fingerprint="b" * 64, name="实播版本项目",
        department=department, starts_on=FIRST_DAY.replace(day=1),
    )
    version = apps.get_model("pm", "ProjectVersion").objects.create(
        project=project, revision_no=1, effective_from_at=START - timedelta(days=1), department=department,
        department_name_snapshot=department.name, project_name_snapshot=project.name,
        project_status_code="ONGOING", recorded_at=START,
    )
    room = apps.get_model("pm", "LiveRoom").objects.create(room_code="9501", name="实播版本直播间")
    link = apps.get_model("pm", "ProjectRoom").objects.create(
        project=project, room=room, valid_from=project.starts_on, status_code="CONFIRMED", confirmed_at=START,
    )
    employees = apps.get_model("hr", "Employee").objects
    return link, version, employees.create(full_name="原实播员工"), employees.create(full_name="实际实播员工")


class LiveFactVersionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.room, cls.project_version, cls.original_employee, cls.corrected_employee = _fixture(runtime_apps)

    def session(self, *, previous=None, day=FIRST_DAY, status=ConfirmationStatus.CONFIRMED, **fields):
        version = {} if previous is None else {
            "revision_no": previous.revision_no + 1, "supersedes": previous, "correction_reason": "重新核对业务归属日",
        }
        return LiveSession.objects.create(**{
            "project_room": self.room, "project_version": self.project_version, "session_key": "live-version-session",
            "business_date": day, "actual_start_at": START, "actual_end_at": END,
            "status_code": status, "confirmed_at": END if status == ConfirmationStatus.CONFIRMED else None,
            **version, **fields,
        })

    def participant(self, session, employee=None, *, previous=None, end=END, **fields):
        version = {} if previous is None else {
            "participant_key": previous.participant_key, "revision_no": previous.revision_no + 1,
            "supersedes": previous, "correction_reason": "重新核对实际参与记录",
        }
        return LiveParticipant.objects.create(**{
            "session": session, "employee": employee or self.original_employee, "role_code": "HOST",
            "joined_at": START, "left_at": end, "status_code": ConfirmationStatus.CONFIRMED, "confirmed_at": END,
            **version, **fields,
        })

    def test_scope_uses_latest_confirmed_even_when_new_day_is_outside_old_filter(self):
        original = self.session()
        draft = self.session(previous=original, day=NEXT_DAY, status=ConfirmationStatus.DRAFT)
        void = self.session(previous=draft, day=NEXT_DAY, status=ConfirmationStatus.VOID)
        current = with_current_live_sessions(LiveSession.objects.all())
        self.assertEqual(list(current), [original])
        revised = self.session(previous=void, day=NEXT_DAY)
        self.assertEqual(list(current.all()), [revised])
        self.assertFalse(with_current_live_sessions(LiveSession.objects.filter(business_date=FIRST_DAY)).exists())
        original.refresh_from_db()
        self.assertEqual((original.business_date, original.status_code, original.revision_no), (FIRST_DAY, "CONFIRMED", 1))

    def test_employee_change_excludes_old_version_from_old_employee_selection(self):
        session = self.session()
        original = self.participant(session)
        draft = self.participant(
            session, self.corrected_employee, previous=original, status_code=ConfirmationStatus.DRAFT, confirmed_at=None,
        )
        void = self.participant(
            session, self.corrected_employee, previous=draft, status_code=ConfirmationStatus.VOID, confirmed_at=None,
        )
        self.assertEqual(list(with_current_live_participants(LiveParticipant.objects.all())), [original])
        corrected = self.participant(session, self.corrected_employee, previous=void)
        self.assertFalse(with_current_live_participants(
            LiveParticipant.objects.filter(employee=self.original_employee),
        ).exists())
        self.assertEqual(list(with_current_live_participants(
            LiveParticipant.objects.filter(employee=self.corrected_employee),
        )), [corrected])
        original.refresh_from_db()
        self.assertEqual(original.employee_id, self.original_employee.pk)
        self.assertEqual(corrected.participant_key, original.participant_key)

    def test_participant_end_only_correction_reuses_natural_tuple_and_preserves_prior(self):
        session = self.session()
        original = self.participant(session)
        corrected = self.participant(session, previous=original, end=END - timedelta(minutes=1))
        self.assertEqual((corrected.session_id, corrected.employee_id, corrected.role_code, corrected.joined_at),
                         (original.session_id, original.employee_id, original.role_code, original.joined_at))
        self.assertEqual(list(with_current_live_participants(LiveParticipant.objects.all())), [corrected])
        self.assertEqual(LiveParticipant.objects.get(pk=original.pk).left_at, END)

    def test_current_participation_requires_current_confirmed_parent(self):
        original_session = self.session()
        original = self.participant(original_session)
        new_session = self.session(previous=original_session, day=NEXT_DAY)
        self.assertFalse(with_current_live_participants(LiveParticipant.objects.all()).exists())
        revised = self.participant(new_session, previous=original)
        self.assertEqual(list(with_current_live_participants(LiveParticipant.objects.all())), [revised])

    def test_database_guards_unique_versions_and_requires_correction_evidence(self):
        original = self.session()
        self.assertEqual(original.revision_no, 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.session()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.session(previous=original, correction_reason=None)
        self.session(previous=original)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.session(previous=original, revision_no=3)

        first = self.participant(original)
        self.assertIsInstance(first.participant_key, UUID)
        self.assertEqual(first.revision_no, 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.participant(original, self.corrected_employee, participant_key=first.participant_key)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.participant(original, revision_no=2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.participant(original, previous=first, correction_reason="")


class LiveFactVersionBackfillTests(TransactionTestCase):
    """从原有物理库迁移，不重写事实或把原状态作废。"""

    def test_forward_migration_backfills_stable_keys_and_preserves_primary_keys(self):
        old = ("pm", "0011_target_breakdown_room")
        current = ("pm", "0012_live_fact_versions")
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([old])
            previous_apps = executor.loader.project_state([old]).apps
            room, version, employee, second = _fixture(previous_apps)
            previous_session = previous_apps.get_model("pm", "LiveSession").objects.create(
                project_room=room, project_version=version, session_key="legacy-session", business_date=FIRST_DAY,
                actual_start_at=START, actual_end_at=END, status_code="CONFIRMED", confirmed_at=END,
            )
            previous_participants = previous_apps.get_model("pm", "LiveParticipant").objects
            originals = [previous_participants.create(
                session=previous_session, employee=person, role_code="HOST", joined_at=START, left_at=END,
                status_code="CONFIRMED", confirmed_at=END,
            ) for person in (employee, second)]

            MigrationExecutor(connection).migrate([current])
            migrated_session = LiveSession.objects.get(pk=previous_session.pk)
            self.assertEqual((migrated_session.session_key, migrated_session.revision_no, migrated_session.business_date),
                             ("legacy-session", 1, FIRST_DAY))
            self.assertIsNone(migrated_session.supersedes_id)
            for original in originals:
                migrated = LiveParticipant.objects.get(pk=original.pk)
                self.assertEqual((migrated.session_id, migrated.employee_id, migrated.joined_at, migrated.updated_at),
                                 (original.session_id, original.employee_id, original.joined_at, original.updated_at))
                self.assertEqual((migrated.revision_no, migrated.participant_key, migrated.status_code),
                                 (1, UUID(int=original.pk), "CONFIRMED"))
                self.assertIsNone(migrated.supersedes_id)

            replacement = LiveSession.objects.create(
                project_room_id=migrated_session.project_room_id, project_version_id=migrated_session.project_version_id,
                session_key=migrated_session.session_key, revision_no=2, supersedes=migrated_session,
                correction_reason="核对原场次归属日", business_date=NEXT_DAY, actual_start_at=START, actual_end_at=END,
                status_code=ConfirmationStatus.CONFIRMED, confirmed_at=END,
            )
            with self.assertRaises(IrreversibleError):
                MigrationExecutor(connection).migrate([old])
            self.assertTrue(LiveSession.objects.filter(pk=replacement.pk, supersedes_id=migrated_session.pk).exists())
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
