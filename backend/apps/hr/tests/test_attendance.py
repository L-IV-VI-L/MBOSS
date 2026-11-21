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
    AttendanceLiveEvidenceError,
    AttendanceSource,
    confirm_attendance_month,
    list_attendance_live_evidence,
    list_attendance_months,
    record_attendance_month,
)
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, payroll_amounts, prepare_payroll, record_payroll_adjustment, record_tax_feedback,
)
from apps.hr.services.payroll_attendance_corrections import review_attendance_correction
from apps.hr.services.payroll_adjustment_sources import linked_adjustment_needs_review, list_payroll_adjustment_sources
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_readiness import get_payroll_readiness
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import (
    confirm_live_participant,
    confirm_live_session,
    record_live_participant,
    record_live_session,
    record_project_member,
)
from apps.pm.violations_models import Violation, ViolationParty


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

    def _revise_participant(self, original, *, session=None, status=ConfirmationStatus.CONFIRMED, other_member=None):
        return LiveParticipant.objects.create(
            participant_key=original.participant_key, revision_no=original.revision_no + 1, supersedes=original,
            correction_reason="复核实际参与", session=session or original.session,
            employee_id=other_member.employee_id if other_member is not None else original.employee_id,
            member=other_member or original.member, role_code=original.role_code,
            joined_at=original.joined_at, left_at=original.left_at, duration_seconds=original.duration_seconds,
            status_code=status, confirmed_at=timezone.now() if status == ConfirmationStatus.CONFIRMED else None,
        )

    @override_settings(ROOT_URLCONF="apps.pm.tests.attendance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_scene_revision_moves_business_day_and_stale_attendance_remains_replayable(self):
        original = self.participants[1]
        old = self.record(evidence=[self.pm_line(1)], confirm=True)
        draft = self.record(
            source=AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1"),
            supersedes_id=old.pk, adjustment_reason="出勤核对草稿", evidence=[self.pm_line(1)],
        )
        next_day = self.day + timedelta(days=1)
        parent = original.session
        corrected_session = LiveSession.objects.create(
            project_room=parent.project_room, project_version=parent.project_version,
            session_key=parent.session_key, revision_no=2, supersedes=parent, correction_reason="核实跨日归属",
            business_date=next_day, actual_start_at=parent.actual_start_at, actual_end_at=parent.actual_end_at,
            duration_seconds=parent.duration_seconds, status_code=ConfirmationStatus.DRAFT,
        )
        rows, _ = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk)
        self.assertIn(original.pk, [row.pk for row in rows])
        corrected_session.status_code = ConfirmationStatus.CONFIRMED
        corrected_session.confirmed_at = timezone.now()
        corrected_session.save(update_fields=["status_code", "confirmed_at"])
        rows, _ = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk)
        self.assertNotIn(original.pk, [row.pk for row in rows])
        with self.assertRaises(AttendanceLiveEvidenceError):
            confirm_attendance_month(draft.pk)
        self.assertEqual(self.record(evidence=[self.pm_line(1)], confirm=True).pk, old.pk)
        self.assertEqual(confirm_attendance_month(old.pk).pk, old.pk)

        replacement = self._revise_participant(original, session=corrected_session)
        latest = self.record(
            source=AttendanceSource("IMPORT", "attendance-sheet", "version-3", "row-1"),
            supersedes_id=draft.pk, adjustment_reason="采用新版业务日", confirm=True,
            evidence=[self.pm_line(1, business_date=next_day, live_participant_id=replacement.pk,
                                  source=AttendanceSource("PM", str(replacement.pk), "2"))],
        )
        self.assertEqual(latest.evidence.get().business_date, next_day)
        self.assertEqual(latest.evidence.get().ended_at, original.left_at)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            old_payload = self.client.get(f"/api/preview/attendance/{old.pk}/evidence/").json()
            overview = self.client.get("/api/preview/attendance/", {"period_month": self.month}).json()
            stale_confirmation = self.client.post(
                f"/api/preview/attendance/{draft.pk}/confirm/", {}, content_type="application/json",
            )
            stale_submission = self.client.post("/api/preview/attendance/", {
                "employee_id": self.employment.employee_id, "employment_id": self.employment.pk,
                "period_month": self.month.isoformat(), "unit_code": "DAY", "required_units": "24", "credited_units": "20",
                "source_record_key": "new-attempt", "source_version_key": "1", "evidence_ids": [original.pk],
            }, content_type="application/json")
        self.assertTrue(old_payload["items"][0]["live_evidence_needs_review"])
        self.assertEqual(old_payload["items"][0]["business_date"], self.day.isoformat())
        self.assertEqual(old_payload["items"][0]["session_revision"], 1)
        self.assertEqual(old_payload["items"][0]["live_participant_id"], original.pk)
        self.assertEqual({row["id"]: row["live_evidence_needs_review"] for row in overview["items"]},
                         {old.pk: True, draft.pk: True, latest.pk: False})
        self.assertEqual(stale_confirmation.status_code, 400)
        self.assertEqual(stale_submission.json(), {
            "attendance_validation": "attendance_live_evidence_changed", "stale_live_participant_ids": [original.pk],
        })

    def test_participation_correction_switches_employee_without_reassigning_old_attendance(self):
        original = self.participants[0]
        member = record_project_member(
            project_id=original.session.project_room.project_id, project_room_id=original.session.project_room_id,
            employee_id=self.other_employment.employee_id, role_code="HOST", valid_from=self.month,
        )
        old = self.record(evidence=[self.pm_line()], confirm=True)
        revision = self._revise_participant(original, other_member=member, status=ConfirmationStatus.DRAFT)
        rows, _ = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk)
        self.assertIn(original.pk, [row.pk for row in rows])
        revision.status_code = ConfirmationStatus.CONFIRMED
        revision.confirmed_at = timezone.now()
        revision.save(update_fields=["status_code", "confirmed_at"])
        rows, _ = list_attendance_live_evidence(period_month=self.month, employment_id=self.employment.pk)
        self.assertNotIn(original.pk, [row.pk for row in rows])
        rows, _ = list_attendance_live_evidence(period_month=self.month, employment_id=self.other_employment.pk)
        self.assertEqual([row.pk for row in rows], [revision.pk])
        correction = {
            "source": AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1"),
            "supersedes_id": old.pk, "adjustment_reason": "替换员工后复核原任用",
        }
        with self.assertRaises(AttendanceLiveEvidenceError):
            self.record(evidence=[self.pm_line()], **correction)
        with self.assertRaisesMessage(ValidationError, "请选择该员工"):
            self.record(evidence=[self.pm_line(live_participant_id=revision.pk)], **correction)
        self.assertEqual(self.record(evidence=[self.pm_line()], confirm=True).pk, old.pk)
        self.assertEqual(old.employee_id, self.employment.employee_id)

    def test_stale_live_evidence_blocks_new_gross_but_preserves_frozen_wage_and_correction_baseline(self):
        attendance = self.record(evidence=[self.pm_line()], confirm=True)
        wage = record_wage_standard(
            employee_id=self.employment.employee_id, employment_id=self.employment.pk, valid_from=self.month,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "600.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="attendance-versions", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        original_batch = create_payroll_batch(
            batch_code="LIVE-HISTORY", period_month=self.month, business_period_start=self.month, business_period_end=date(2026, 12, 1),
        )
        trial_batch = create_payroll_batch(
            batch_code="LIVE-DRAFT", period_month=self.month, business_period_start=self.month, business_period_end=date(2026, 12, 1),
        )
        payroll_args = {"employment_id": self.employment.pk, "attendance_id": attendance.pk}
        trial = prepare_payroll(batch_id=trial_batch.pk, **payroll_args)
        frozen = confirm_payroll_gross(prepare_payroll(batch_id=original_batch.pk, **payroll_args).pk)
        tax = record_tax_feedback(
            payroll_id=frozen.pk, gross_fingerprint=frozen.gross_fingerprint, tax_amount="0",
            source=FeedbackSource("FINANCE", "attendance-versions", "1"),
        )
        social = confirm_social_input(record_social_input(
            employee_id=self.employment.employee_id, period_month=self.month, source_system_code="FINANCE",
            source_record_key="attendance-versions", source_version_key="1", personal_amount="0", employer_amount="0",
        ).pk)
        frozen = confirm_payroll_net(frozen.pk, social_input_id=social.pk, tax_input_id=tax.pk)
        close_payroll_batch(original_batch.pk)
        line = frozen.lines.get(line_code="ATTENDANCE")
        original_amounts = payroll_amounts(frozen)
        replacement = self._revise_participant(self.participants[0])

        readiness = get_payroll_readiness(batch_id=trial_batch.pk, employment_id=self.employment.pk)
        self.assertEqual(readiness["stages"][1]["issues"][0]["code"], "attendance_live_evidence_changed")
        with self.assertRaises(AttendanceLiveEvidenceError):
            confirm_payroll_gross(trial.pk)
        self.assertEqual(prepare_payroll(batch_id=trial_batch.pk, **payroll_args).pk, trial.pk)
        self.assertEqual(confirm_payroll_gross(frozen.pk).gross_fingerprint, frozen.gross_fingerprint)
        self.assertEqual(payroll_amounts(frozen), original_amounts)
        with override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True), patch.dict(
            settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab",
        ):
            overview = self.client.get("/api/preview/payroll/", {"period_month": self.month.isoformat()}).json()
        self.assertEqual({item["id"]: item["attendance_live_evidence_needs_review"] for item in overview["rows"]},
                         {trial.pk: True, frozen.pk: False})
        self.assertFalse(overview["attendance"])
        next_batch = create_payroll_batch(
            batch_code="LIVE-NEW", period_month=self.month, business_period_start=self.month, business_period_end=date(2026, 12, 1),
        )
        with self.assertRaises(AttendanceLiveEvidenceError):
            prepare_payroll(batch_id=next_batch.pk, **payroll_args)
        newer = self.record(
            source=AttendanceSource("IMPORT", "attendance-sheet", "version-2", "row-1"),
            supersedes_id=attendance.pk, adjustment_reason="采用新版实际参与", credited_units="22", confirm=True,
            evidence=[self.pm_line(live_participant_id=replacement.pk, source=AttendanceSource("PM", str(replacement.pk), "2"))],
        )
        readiness = get_payroll_readiness(batch_id=next_batch.pk, employment_id=self.employment.pk)
        self.assertEqual(readiness["stages"][0]["status_code"], "BLOCKED")
        self.assertEqual(readiness["stages"][0]["issues"][0]["code"], "PAYROLL_PERIOD_CONSUMED")
        with self.assertRaisesMessage(ValidationError, "计薪期间已进入其他工资批次"):
            prepare_payroll(batch_id=next_batch.pk, **(payroll_args | {"attendance_id": newer.pk}))
        review = review_attendance_correction(line.pk)
        self.assertEqual((review.original.pk, review.revised.pk, review.delta), (attendance.pk, newer.pk, Decimal("50.00")))
        self._revise_participant(replacement)
        with self.assertRaises(AttendanceLiveEvidenceError):
            review_attendance_correction(line.pk)
        self.assertEqual(payroll_amounts(frozen), original_amounts)

    def test_violation_adopting_replaced_live_participation_cannot_freeze_new_wages(self):
        participant = self.participants[0]
        event = Violation.objects.create(
            project=participant.session.project_room.project, session=participant.session, violation_key="phase25-live-violation",
            source_record_key="phase25-live-violation", source_version_key="1", source_fingerprint="a" * 64,
            occurred_at=participant.joined_at, level_code=Violation.Level.ONE,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        party = ViolationParty.objects.create(
            violation=event, employee_id=participant.employee_id, member=participant.member, live_participant=participant,
            responsibility_code=ViolationParty.Responsibility.PRIMARY, hr_effect_code=ViolationParty.HREffect.WAGE_REVIEW,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        wage = record_wage_standard(
            employee_id=self.employment.employee_id, employment_id=self.employment.pk, valid_from=self.month,
            items=[{"item_code": "BASE", "item_name_snapshot": "基本工资", "amount": "600.00", "attendance_policy_code": "PRORATE"}],
            source_system_code="MANUAL", source_record_key="phase25-violation-wage", source_version_key="1",
        )
        confirm_wage_standard(wage.pk)
        attendance = self.record(confirm=True)
        source_scope = {"employment_id": self.employment.pk, "period_month": self.month, "limit": 20}
        self.assertEqual([item["id"] for item in list_payroll_adjustment_sources(**source_scope)["violations"]], [party.pk])
        adjustment_request = {
            "employment_id": self.employment.pk, "period_month": self.month, "category_code": "PENALTY", "amount": "-10",
            "reason": "已核定的手工扣罚", "source": None, "violation_party_id": party.pk,
        }
        adjustment = confirm_payroll_adjustment(record_payroll_adjustment(**adjustment_request).pk)
        options = {"period_month": self.month, "business_period_start": self.month, "business_period_end": date(2026, 12, 1)}
        batch = create_payroll_batch(batch_code="LIVE-VIOLATION-DRAFT", **options)
        fresh_batch = create_payroll_batch(batch_code="LIVE-VIOLATION-NEW", **options)
        inputs = {"employment_id": self.employment.pk, "attendance_id": attendance.pk, "adjustment_ids": [adjustment.pk]}
        trial = prepare_payroll(batch_id=batch.pk, **inputs)
        self._revise_participant(participant)
        self.assertFalse(list_payroll_adjustment_sources(**source_scope)["violations"])
        self.assertTrue(adjustment.__class__.objects.annotate(needs_review=linked_adjustment_needs_review()).get(pk=adjustment.pk).needs_review)
        message = "违规责任采用的实播场次或参与段已更正"
        with self.assertRaisesMessage(ValidationError, message):
            prepare_payroll(batch_id=fresh_batch.pk, **inputs)
        with self.assertRaisesMessage(ValidationError, message):
            confirm_payroll_gross(trial.pk)
        gross = get_payroll_readiness(batch_id=batch.pk, employment_id=self.employment.pk)["stages"][1]
        self.assertEqual(gross["status_code"], "BLOCKED")
        self.assertIn(message, gross["issues"][0]["message"])
        self.assertEqual(record_payroll_adjustment(**adjustment_request).pk, adjustment.pk)
        self.assertEqual(payroll_amounts(trial)["gross_amount"], "490.00")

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
