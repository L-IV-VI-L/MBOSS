"""核对出勤任用归属、计薪输入、来源重放及不可覆盖的历史。"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.attendance_models import AttendanceMonth
from apps.hr.models import Assignment, RecordStatus
from apps.hr.services.attendance import (
    AttendanceEvidenceInput,
    AttendanceSource,
    confirm_attendance_month,
    list_attendance_live_evidence,
    list_attendance_months,
    record_attendance_month,
)
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import (
    confirm_live_participant,
    confirm_live_session,
    record_live_participant,
    record_live_session,
    record_project_member,
)


class AttendanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 11, 1)
        cls.day = date(2026, 11, 3)
        cls.department = Department.objects.create(code="ops", name="运营")
        cls.assignment = AssignmentDetails(cls.department.pk, "主播", Assignment.EmploymentType.REGULAR)
        cls.employment = hire_employee(
            full_name="测试员工甲", employee_no="HR0001", hired_on=cls.month, assignment=cls.assignment
        )
        cls.other_employment = hire_employee(
            full_name="测试员工乙", employee_no="HR0002", hired_on=cls.month, assignment=cls.assignment
        )
        start = datetime(2026, 11, 3, 6, tzinfo=timezone.get_default_timezone())
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="测试客户",
            create_request_key="attendance-client", create_request_fingerprint="a" * 64,
        )
        project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=cls.month, sequence_no=1, name="测试品牌",
            create_request_key="attendance-project", create_request_fingerprint="b" * 64,
            department=cls.department, starts_on=cls.month,
        )
        ProjectVersion.objects.create(
            project=project, revision_no=1, effective_from_at=start - timedelta(days=2),
            department=cls.department, department_name_snapshot=cls.department.name,
            project_name_snapshot=project.name, project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        room = LiveRoom.objects.create(room_code="1", name="直播间")
        project_room = ProjectRoom.objects.create(
            project=project, room=room, valid_from=cls.month,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        member = record_project_member(
            project_id=project.pk, project_room_id=project_room.pk, employee_id=cls.employment.employee_id,
            role_code="HOST", valid_from=cls.month,
        )
        cls.participants = []
        for index, (offset, length) in enumerate(((0, 270), (14, 240)), start=1):
            begin = start + timedelta(hours=offset)
            end = begin + timedelta(minutes=length)
            session = record_live_session(
                project_room_id=project_room.pk, session_key=f"attendance-session-{index}",
                actual_start_at=begin, actual_end_at=end, business_date=cls.day,
            )
            confirm_live_session(session.pk)
            participation = record_live_participant(
                session_id=session.pk, employee_id=cls.employment.employee_id, member_id=member.pk,
                role_code="HOST", joined_at=begin, left_at=end,
            )
            cls.participants.append(confirm_live_participant(participation.pk))

    def record(self, **overrides):
        values = {
            "employee_id": self.employment.employee_id,
            "employment_id": self.employment.pk,
            "period_month": self.month,
            "source": AttendanceSource("IMPORT", "attendance-sheet", "version-1", "row-1"),
            "unit_code": AttendanceMonth.Unit.DAY,
            "required_units": "24",
            "credited_units": "20",
        }
        return record_attendance_month(**(values | overrides))

    def pm_line(self, index=0, **overrides):
        participant = self.participants[index]
        return replace(
            AttendanceEvidenceInput(
                self.day, AttendanceSource("PM", str(participant.pk), "confirmed-1"),
                live_participant_id=participant.pk,
            ),
            **overrides,
        )

    @override_settings(ROOT_URLCONF="apps.pm.tests.attendance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_confirmed_live_evidence_follows_employment_and_business_date(self):
        leave_employment(employment_id=self.employment.pk, left_on=self.day)
        renewed = rehire_employee(
            employee_id=self.employment.employee_id, employee_no="HR0003",
            hired_on=self.day + timedelta(days=1), assignment=self.assignment,
        )
        start = datetime(2026, 11, 30, 23, 40, tzinfo=timezone.get_default_timezone())
        end = start + timedelta(minutes=45)
        original = self.participants[0]
        session = record_live_session(
            project_room_id=original.session.project_room_id, session_key="attendance-cross-month",
            actual_start_at=start, actual_end_at=end, business_date=start.date(),
        )
        confirm_live_session(session.pk)
        fields = {
            "session_id": session.pk, "employee_id": renewed.employee_id, "member_id": original.member_id, "role_code": "HOST",
        }
        first = record_live_participant(**fields, joined_at=start, left_at=end - timedelta(minutes=10))
        confirm_live_participant(first.pk)
        record_live_participant(**fields, joined_at=end - timedelta(minutes=10), left_at=end)

        endpoint = "/api/preview/attendance/evidence-options/"
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            old = self.client.get(endpoint, {"period_month": self.month, "employment_id": self.employment.pk}).json()
            new = self.client.get(endpoint, {"period_month": self.month, "employment_id": renewed.pk}).json()
            next_month = self.client.get(endpoint, {"period_month": "2026-12-01", "employment_id": renewed.pk}).json()
            bad_cursor = self.client.get(endpoint, {"period_month": self.month, "employment_id": renewed.pk, "cursor": "-1"})
            with CaptureQueriesContext(connection) as queries:
                overview = self.client.get("/api/preview/attendance/", {"period_month": self.month}).json()
        self.assertEqual([row["id"] for row in old["items"]], [row.pk for row in self.participants])
        self.assertEqual([row["id"] for row in new["items"]], [first.pk])
        self.assertEqual(new["items"][0]["business_date"], "2026-11-30")
        self.assertEqual(new["items"][0]["ended_at"], "2026-12-01T00:15:00+08:00")
        self.assertEqual(new["items"][0]["project_name"], "测试品牌")
        self.assertEqual(new["items"][0]["role_name"], "主播")
        self.assertEqual(next_month["items"], [])
        self.assertEqual(bad_cursor.status_code, 400)
        self.assertEqual(set(overview), {"items", "employments"})
        self.assertFalse(any(LiveParticipant._meta.db_table in query["sql"] for query in queries))
        with self.assertRaises(ValidationError):
            list_attendance_live_evidence(period_month=self.month, employment_id=None)

    def test_live_evidence_keyset_is_bounded_after_employee_filter(self):
        start = datetime(2026, 11, 10, 8, tzinfo=timezone.get_default_timezone())
        original = self.participants[0]
        session = record_live_session(
            project_room_id=original.session.project_room_id, session_key="attendance-many-participations",
            actual_start_at=start, actual_end_at=start + timedelta(hours=1), business_date=start.date(),
        )
        confirm_live_session(session.pk)
        unrelated_member = record_project_member(
            project_id=original.session.project_room.project_id, project_room_id=original.session.project_room_id,
            employee_id=self.other_employment.employee_id, role_code="HOST", valid_from=self.month,
        )
        # 以不同的实际时段造数量边界，先写入 205 个其他员工的参与段。
        confirmed_at = timezone.now()
        rows = []
        for member, size, spacing in ((unrelated_member, 205, 10), (original.member, 51, 60)):
            for index in range(size):
                joined_at = start + timedelta(seconds=index * spacing)
                rows.append(LiveParticipant(
                    session=session, employee_id=member.employee_id, member=member, role_code="HOST",
                    joined_at=joined_at, left_at=joined_at + timedelta(seconds=5), duration_seconds=5,
                    status_code=ConfirmationStatus.CONFIRMED, confirmed_at=confirmed_at,
                ))
        LiveParticipant.objects.bulk_create(rows)
        expected = [row.pk for row in self.participants] + list(session.participants.filter(
            employee_id=self.employment.employee_id,
        ).order_by("pk").values_list("pk", flat=True))

        first, cursor = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk)
        second, final = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk, cursor=cursor)
        self.assertEqual(len(first), 50)
        self.assertEqual(cursor, first[-1].pk)
        self.assertEqual([row.pk for row in first + second], expected)
        self.assertIsNone(final)

    @override_settings(ROOT_URLCONF="apps.pm.tests.attendance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_history_shows_exact_old_evidence_and_separate_attendance_units(self):
        started = self.participants[0].joined_at.replace(microsecond=123456)
        manual = AttendanceEvidenceInput(
            self.day, AttendanceSource("MANUAL", "reviewed-ledger", "v1", "R2", "核对台账"),
            started_at=started, ended_at=started + timedelta(minutes=15), duration_seconds=900, credited_units="0",
            conversion_rule_snapshot="人工已核定为零",
        )
        old = self.record(evidence=[self.pm_line(), manual], credited_units="2", confirm=True)
        new = self.record(
            source=AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1"),
            supersedes_id=old.pk, adjustment_reason="出勤更正", evidence=[self.pm_line(1)], credited_units="1", confirm=True,
        )
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            old_payload = self.client.get(f"/api/preview/attendance/{old.pk}/evidence/").json()
            new_payload = self.client.get(f"/api/preview/attendance/{new.pk}/evidence/").json()
            missing = self.client.get("/api/preview/attendance/999999/evidence/")
        self.assertEqual(Decimal(old_payload["credited_units"]), Decimal("2"))
        self.assertEqual(Decimal(new_payload["credited_units"]), Decimal("1"))
        self.assertEqual(old_payload["items"][0]["live_participant_id"], self.participants[0].pk)
        self.assertEqual(new_payload["items"][0]["live_participant_id"], self.participants[1].pk)
        self.assertIsNone(old_payload["items"][0]["credited_units"])
        frozen = old_payload["items"][1]
        self.assertEqual(frozen["started_at"], "2026-11-03T06:00:00.123456+08:00")
        self.assertEqual(frozen["source_line_key"], "R2")
        self.assertEqual(frozen["conversion_rule_snapshot"], "人工已核定为零")
        self.assertEqual(Decimal(frozen["credited_units"]), Decimal("0"))
        self.assertIsNone(frozen["session_key"])
        self.assertEqual(missing.status_code, 404)

    def test_missing_inputs_stay_pending_and_zero_is_explicit(self):
        pending = self.record(employment_id=None, unit_code="UNRESOLVED", required_units=None)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(pending.required_units)
        with self.assertRaises(ValidationError):
            confirm_attendance_month(pending.pk)

        ready = self.record(
            supersedes_id=pending.pk, source=AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1"),
            required_units="0", credited_units="0",
        )
        self.assertEqual(ready.status_code, RecordStatus.DRAFT)
        result = confirm_attendance_month(ready.pk)
        self.assertEqual(result.status_code, RecordStatus.CONFIRMED)
        self.assertEqual(result.required_units, Decimal("0.000"))
        self.assertEqual(confirm_attendance_month(ready.pk).confirmed_at, result.confirmed_at)

    def test_explicit_same_day_two_units_keep_both_pm_segments(self):
        lines = [self.pm_line(index, credited_units="1", conversion_rule_snapshot="人工确认本场计一日") for index in (0, 1)]
        result = self.record(evidence=lines, credited_units="2", confirm=True)
        self.assertEqual(result.status_code, RecordStatus.CONFIRMED)
        evidence = list(result.evidence.all())
        self.assertEqual([line.credited_units for line in evidence], [Decimal("1"), Decimal("1")])
        self.assertEqual([line.business_date for line in evidence], [self.day, self.day])
        self.assertEqual([line.duration_seconds for line in evidence], [16_200, 14_400])
        self.assertEqual(evidence[0].started_at, self.participants[0].joined_at)
        self.assertEqual(self.record(evidence=lines, credited_units="2", confirm=True).pk, result.pk)

    def test_rejects_wrong_employee_period_and_modified_pm_fact(self):
        for overrides in (
            {"employment_id": self.other_employment.pk},
            {"period_month": date(2026, 11, 2)},
            {"employee_id": self.other_employment.employee_id, "employment_id": self.other_employment.pk,
             "evidence": [self.pm_line()]},
            {"evidence": [self.pm_line(business_date=date(2026, 11, 4))]},
            {"evidence": [self.pm_line(duration_seconds=900)]},
            {"evidence": [self.pm_line(credited_units="1")]},
            {"credited_units": "1.1111"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                self.record(**overrides)
        self.assertFalse(AttendanceMonth.objects.exists())

    def test_replay_and_correction_preserve_previous_version(self):
        original = self.record(credited_units="20.125", evidence=[self.pm_line()], confirm=True)
        self.assertIsNone(original.evidence.get().credited_units)
        with self.assertRaisesMessage(ValidationError, "内容更正须使用新版本"):
            self.record(credited_units="21", evidence=[self.pm_line()], confirm=True)

        correction_source = AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1")
        correction_line = AttendanceEvidenceInput(
            self.day, AttendanceSource("MANUAL", "deduct-1", "v1"),
            credited_units="-0.125", conversion_rule_snapshot="扣回重复计入的部分",
        )
        corrected = self.record(
            source=correction_source, supersedes_id=original.pk, credited_units="20",
            evidence=[self.pm_line(), correction_line], adjustment_reason="确认重复记录", confirm=True,
        )
        with self.assertRaisesMessage(ValidationError, "最新出勤版本"):
            self.record(
                source=replace(correction_source, version_key="version-3"), supersedes_id=original.pk,
                adjustment_reason="旧版不允许再次更正",
            )
        self.assertEqual(corrected.revision_no, 2)
        self.assertEqual(corrected.supersedes_id, original.pk)
        original.refresh_from_db()
        self.assertEqual(original.credited_units, Decimal("20.125"))
        self.assertEqual(original.status_code, RecordStatus.CONFIRMED)
        self.assertEqual(original.evidence.count(), 1)
        self.assertEqual(corrected.evidence.get(line_no=2).credited_units, Decimal("-0.125"))

    def test_same_month_rehire_tracks_separate_employments_and_rejects_wrong_day(self):
        leave_employment(employment_id=self.employment.pk, left_on=self.day)
        rehire = rehire_employee(
            employee_id=self.employment.employee_id, employee_no="HR0003",
            hired_on=date(2026, 11, 10), assignment=self.assignment,
        )
        first = self.record(credited_units="2", required_units="3", evidence=[self.pm_line()], confirm=True)
        other_source = AttendanceSource("MANUAL", "second-employment", "v1")
        with self.assertRaisesMessage(ValidationError, "不在所选任用期间"):
            self.record(employment_id=rehire.pk, source=other_source, evidence=[self.pm_line()])
        second = self.record(employment_id=rehire.pk, source=other_source, confirm=True)
        self.assertIsNone(second.supersedes_id)
        self.assertEqual(second.revision_no, first.revision_no + 1)
        self.assertEqual(list(list_attendance_months(period_month=self.month, employment_id=rehire.pk)), [second])
