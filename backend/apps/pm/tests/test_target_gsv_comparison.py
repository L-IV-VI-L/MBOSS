"""验证月度拆分目标与当前实播 GSV 对照的来源和覆盖边界。"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, Project, ProjectMember, ProjectRoom, ProjectVersion
from apps.pm.project_lifecycle_models import TargetBreakdown
from apps.pm.services.business_days import record_business_day_review
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric, record_metric_capture,
    record_performance_attribution, record_session_metric,
)
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, confirm_monthly_metric, record_live_participant, record_live_session,
    record_monthly_metric, record_project_member,
)
from apps.pm.services.project_lifecycle import (
    confirm_monthly_target, record_monthly_target, suggest_day_weight_targets, suggest_scope_weight_targets,
)
from apps.pm.services.target_gsv_comparison import get_target_gsv_comparison
from apps.pm.tests.project_overview_preview_urls import target_gsv_comparison


class TargetGsvComparisonTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 11, 1)
        cls.zone = ZoneInfo("Asia/Shanghai")
        cls.start = datetime(2026, 11, 30, 22, tzinfo=cls.zone)
        department = Department.objects.create(code="target-gsv", name="目标核对")
        client = Client.objects.create(client_code="C2026110001", code_month=cls.month, sequence_no=1,
                                       create_request_key="target-gsv-client", create_request_fingerprint="a" * 64, name="目标客户")
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="target-gsv-project", create_request_fingerprint="b" * 64,
            department=department, starts_on=cls.month, name="目标品牌",
        )
        cls.version = ProjectVersion.objects.create(
            project=cls.project, revision_no=1, department=department, department_name_snapshot=department.name,
            effective_from_at=datetime(2026, 11, 1, tzinfo=cls.zone), project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        cls.link = ProjectRoom.objects.create(
            project=cls.project, room=LiveRoom.objects.create(room_code="1", name="核对直播间"), valid_from=cls.month,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.person = Employee.objects.create(full_name="确认主播")
        cls.member = record_project_member(project_id=cls.project.pk, project_room_id=cls.link.pk,
                                           employee_id=cls.person.pk, role_code="HOST", valid_from=cls.month)
        cls.coarse_member = ProjectMember.objects.create(
            project=cls.project, employee=cls.person, role_code="HOST", role_name_snapshot="项目主播名单",
            valid_from=cls.month, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def budget(self, *, amount="100", room=True, member=None, prior=None, manual=None, confirm=True):
        args = {"project_id": self.project.pk, "period_month": self.month, "target_gsv": amount}
        adoptions = []
        for scope, target in (("ROOM", self.link if room else None), ("EMPLOYEE", member)):
            if target is not None:
                planned = suggest_scope_weight_targets(**args, scope_code=scope, tail_id=target.pk,
                                                       weights=[{"object_id": target.pk, "weight": "1"}])
                adoptions.append({"basis": planned["basis"], "digest": planned["digest"]})
        row = record_monthly_target(**args, request_key=f"budget-{prior.pk if prior else 'first'}", scope_weight_suggestions=adoptions,
                                    supersedes_id=prior.pk if prior else None, change_reason="复核目标" if prior else None,
                                    breakdowns=manual)
        return confirm_monthly_target(row.pk) if confirm else row

    def session(self, key, *, start=None, link=None, confirm=True, business_date=None):
        start = start or self.start
        session = record_live_session(project_room_id=(link or self.link).pk, session_key=key, actual_start_at=start,
                                      actual_end_at=start + timedelta(hours=4),
                                      business_date=business_date or (start.date() if confirm else None))
        return confirm_live_session(session.pk) if confirm else session

    def participant(self, session, *, confirm=True, member=None):
        participant = record_live_participant(session_id=session.pk, employee_id=self.person.pk, role_code="HOST",
                                              member_id=(member or self.member).pk, joined_at=session.actual_start_at,
                                              left_at=session.actual_end_at, performance_share="1")
        return confirm_live_participant(participant.pk) if confirm else participant

    def capture(self, session, key, *, amount, participant=None, end=None, previous=None, confirm=True):
        end = end or session.actual_end_at
        record = record_metric_capture(
            project_id=self.project.pk, scope_code="PARTICIPANT" if participant else "SESSION", session_id=session.pk,
            live_participant_id=participant.pk if participant else None, reading_kind_code="INTERVAL",
            source_record_key=key, source_version_key="V2" if previous else "V1", captured_at=end,
            coverage_start_at=session.actual_start_at, coverage_end_at=end, gmv="500", gsv=amount,
            supersedes_id=previous.pk if previous else None, correction_reason="读数更正" if previous else None,
        )
        return confirm_metric_capture(record.pk) if confirm else record

    def interval(self, session, capture):
        return confirm_session_metric(record_session_metric(session_id=session.pk, interval_start_at=session.actual_start_at,
                                                           interval_end_at=capture.coverage_end_at, end_capture_id=capture.pk).pk)

    def report(self, dimension="ROOM"):
        return get_target_gsv_comparison(project_id=self.project.pk, period_month=self.month, dimension=dimension)

    def day_budget(self, day, *, amount="100", manual=False):
        args = {"project_id": self.project.pk, "period_month": self.month, "target_gsv": amount}
        if manual:
            row = record_monthly_target(**args, request_key="day-target", breakdowns=[{
                "target_scope_code": "DAY", "metric_code": "GSV", "business_date": day, "target_value": amount,
            }])
        else:
            proposed = suggest_day_weight_targets(**args, day_weights=[{"business_date": day.isoformat(), "weight": "1"}],
                                                  tail_day=day.isoformat())
            row = record_monthly_target(**args, request_key="day-target", day_weight_suggestion={
                key: proposed[key] for key in ("basis", "digest")
            })
        return confirm_monthly_target(row.pk)

    def extra_link(self, *, same_physical_room=False):
        return ProjectRoom.objects.create(
            project=self.project,
            room=self.link.room if same_physical_room else LiveRoom.objects.create(room_code="2", name="并行直播间"),
            valid_from=self.start.date() if same_physical_room else self.month,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def test_cross_month_room_and_personal_sources_are_distinct_and_keep_explicit_zero(self):
        budget = self.budget(member=self.member)
        session = self.session("cross-month")
        participant = self.participant(session)
        room_capture = self.capture(session, "room-gsv", amount="75.123456")
        interval = self.interval(session, room_capture)
        personal = self.capture(session, "personal-gsv", amount="0", participant=participant)
        attribution = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=participant.pk, session_metric_id=interval.pk, attribution_method_code="HOST_SHARE",
            gsv_source_capture_id=personal.pk,
        ).pk)
        row = self.report()["items"][0]
        self.assertEqual((row["actual_gsv"], row["completion_percent"], row["status_code"]),
                         (Decimal("75.123456"), Decimal("75.12"), "COMPLETE"))
        self.assertEqual((row["overlap_through"], row["evidence"]["session_ids"]), ("2026-11-30", [session.pk]))
        source = row["evidence"]["sources"][0]
        self.assertEqual((source["metric_id"], source["gsv_capture_id"], source["attribution_id"]), (interval.pk, room_capture.pk, None))
        host = self.report("EMPLOYEE")["items"][0]
        self.assertEqual((host["actual_gsv"], host["completion_percent"], host["status_code"]), (Decimal(0), Decimal("0.00"), "COMPLETE"))
        self.assertEqual(host["evidence"]["participant_ids"], [participant.pk])
        source = host["evidence"]["sources"][0]
        self.assertEqual((source["gsv_capture_id"], source["attribution_id"]), (personal.pk, attribution.pk))

        # 后续草稿不会取代当前确认目标。
        self.budget(amount="110", member=self.member, prior=budget, confirm=False)
        self.assertEqual(self.report()["target_id"], budget.pk)

    def test_draft_undated_activity_and_pending_participation_block_actual(self):
        self.budget(member=self.member)
        session = self.session("confirmed")
        self.interval(session, self.capture(session, "confirmed-gsv", amount="80"))
        undated = self.session("missing-business-day", start=self.start - timedelta(days=2), confirm=False)
        pending_session = self.session("has-pending-participant", start=self.start - timedelta(days=1))
        participant = self.participant(pending_session, confirm=False)
        room = self.report()["items"][0]
        self.assertEqual((room["confirmed_gsv_subtotal"], room["actual_gsv"], room["completion_percent"]), (Decimal(80), None, None))
        self.assertEqual(room["evidence"]["blocking_session_ids"], [undated.pk])
        self.assertIn("INCOMPLETE_COVERAGE", room["issues"])
        self.assertEqual(room["status_code"], "PENDING_ACTIVITY")
        host = self.report("EMPLOYEE")["items"][0]
        self.assertEqual(host["evidence"]["blocking_participant_ids"], [participant.pk])
        self.assertIsNone(host["actual_gsv"])

    def test_draft_correction_keeps_current_source_but_confirmed_correction_requires_review(self):
        self.budget()
        session = self.session("correction")
        original = self.capture(session, "corrected-gsv", amount="80")
        self.interval(session, original)
        changed = self.capture(session, "corrected-gsv", amount="90", previous=original, confirm=False)
        self.assertEqual(self.report()["items"][0]["actual_gsv"], Decimal(80))
        confirm_metric_capture(changed.pk)
        row = self.report()["items"][0]
        self.assertEqual((row["status_code"], row["actual_gsv"], row["confirmed_gsv_subtotal"]), ("NO_GSV_SOURCE", None, None))
        self.assertEqual(row["evidence"]["sources"], [])

    def test_corrected_participant_no_longer_contributes_to_old_employee_target(self):
        self.budget(member=self.member)
        session = self.session("corrected-person")
        original = self.participant(session)
        room_capture = self.capture(session, "corrected-person-room-gsv", amount="80")
        interval = self.interval(session, room_capture)
        capture = self.capture(session, "corrected-person-personal-gsv", amount="30", participant=original)
        confirm_performance_attribution(record_performance_attribution(
            live_participant_id=original.pk, session_metric_id=interval.pk, attribution_method_code="HOST_SHARE",
            gsv_source_capture_id=capture.pk,
        ).pk)
        replacement_employee = Employee.objects.create(full_name="更正实际主播")
        member = record_project_member(project_id=self.project.pk, project_room_id=self.link.pk,
                                       employee_id=replacement_employee.pk, role_code="HOST", valid_from=self.month)
        replacement = LiveParticipant.objects.create(
            session=session, employee=replacement_employee, member=member, role_code="HOST",
            joined_at=original.joined_at, left_at=original.left_at, participant_key=original.participant_key,
            revision_no=2, supersedes=original, correction_reason="核对实际参与人",
        )
        self.assertEqual(self.report("EMPLOYEE")["items"][0]["actual_gsv"], Decimal(30))
        LiveParticipant.objects.filter(pk=replacement.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        host = self.report("EMPLOYEE")["items"][0]
        self.assertEqual((host["status_code"], host["actual_gsv"], host["evidence"]["participant_ids"]),
                         ("NO_CONFIRMED_ACTIVITY", None, []))
        self.assertEqual(self.report()["items"][0]["actual_gsv"], Decimal(80))
        self.assertEqual(LiveParticipant.objects.get(pk=original.pk).employee_id, self.person.pk)

    def test_overlapping_activities_are_never_summed(self):
        self.budget()
        session = self.session("overlap-a")
        self.session("overlap-b", start=self.start + timedelta(minutes=15))
        first = self.capture(session, "first-gsv", amount="80")
        self.interval(session, first)
        row = self.report()["items"][0]
        self.assertEqual((row["status_code"], row["actual_gsv"], row["confirmed_gsv_subtotal"]), ("OVERLAP", None, None))
        self.assertEqual(row["evidence"]["sources"][0]["gsv_capture_id"], first.pk)

    def test_missing_zero_and_independent_brand_gsv(self):
        self.assertEqual(self.report()["status_code"], "TARGET_MISSING")
        self.budget(amount="0")
        manual = record_monthly_metric(project_id=self.project.pk, project_version_id=self.version.pk,
                                       period_month=self.month, source_system_code="MANUAL", source_record_key="brand-only",
                                       source_version_key="V1", source_line_key="ROOT", live_duration_seconds=3600,
                                       input_manifest={}, final_gsv="1000", gsv_confirmation_note="独立确认品牌 GSV")
        confirm_monthly_metric(manual.pk)
        with patch("apps.pm.services.business_days.timezone.localdate", return_value=self.month):
            record_business_day_review(project_id=self.project.pk, business_date=self.month, decision_code="NO_LIVE",
                                       basis="人工核对无实播", request_key="absence")
        absent = self.report()["items"][0]
        self.assertEqual((absent["target_gsv"], absent["actual_gsv"], absent["status_code"]), (Decimal(0), None, "NO_CONFIRMED_ACTIVITY"))
        session = self.session("zero-denominator")
        self.interval(session, self.capture(session, "present-gsv", amount="30"))
        row = self.report()["items"][0]
        self.assertEqual((row["actual_gsv"], row["completion_percent"], row["status_code"]), (Decimal(30), None, "TARGET_ZERO"))

    def test_scope_issues_preserve_selected_evidence_and_never_substitute_a_role(self):
        self.budget(member=self.member)
        record_project_member(project_id=self.project.pk, employee_id=self.person.pk, role_code="MANAGER", valid_from=self.month)
        self.assertEqual(self.report("EMPLOYEE")["items"][0]["status_code"], "SCOPE_NON_UNIQUE")
        self.link.valid_to = self.month + timedelta(days=3)
        self.link.save(update_fields=["valid_to"])
        room = self.report()["items"][0]
        self.assertEqual((room["status_code"], room["overlap_through"], room["actual_gsv"]), ("SCOPE_CHANGED", "2026-11-30", None))

    def test_coarse_or_unfrozen_personal_target_reports_the_specific_gap(self):
        coarse = self.budget(room=False, member=self.coarse_member)
        self.assertEqual(self.report()["status_code"], "BREAKDOWN_MISSING")
        self.assertEqual(self.report("EMPLOYEE")["items"][0]["status_code"], "UNSUPPORTED_PERSONAL_SCOPE")
        manual = {"target_scope_code": "EMPLOYEE", "member_id": self.member.pk, "metric_code": "GSV", "target_value": "100"}
        self.budget(room=False, prior=coarse, manual=[manual])
        self.assertEqual(self.report("EMPLOYEE")["items"][0]["status_code"], "SCOPE_EVIDENCE_MISSING")

    def test_api_returns_decimal_strings_without_writes_or_gmv_substitution(self):
        self.budget()
        session = self.session("gmv-only")
        self.interval(session, self.capture(session, "only-gmv", amount=None))
        factory = RequestFactory()
        request = factory.get("/preview", {"project_id": self.project.pk, "period_month": self.month.isoformat(), "dimension": "ROOM"})
        with CaptureQueriesContext(connection) as captured:
            report = json.loads(target_gsv_comparison.__wrapped__(request).content)
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in captured))
        row = report["items"][0]
        self.assertEqual((row["target_gsv"], row["actual_gsv"], row["status_code"]), ("100.000000", None, "NO_GSV_SOURCE"))

    def test_day_accepts_simultaneous_rooms_and_uses_recorded_cross_month_day(self):
        day = self.start.date()
        self.day_budget(day)
        first = self.session("day-cross-month-a")
        second = self.session("day-cross-month-b", link=self.extra_link())
        outside = self.session("other-business-day", start=self.start - timedelta(days=1))
        for session, label, amount in ((first, "first", "40.123456"), (second, "second", "20"), (outside, "outside", "900")):
            self.interval(session, self.capture(session, label, amount=amount))

        row = self.report("DAY")["items"][0]
        self.assertEqual((row["business_date"], row["overlap_from"], row["status_code"]), (day.isoformat(), day.isoformat(), "COMPLETE"))
        self.assertEqual((row["actual_gsv"], row["completion_percent"]), (Decimal("60.123456"), Decimal("60.12")))
        self.assertEqual(row["evidence"]["session_ids"], [first.pk, second.pk])
        self.assertEqual(row["evidence"]["target_basis_code"], "DAY_WEIGHT")
        self.assertEqual({entry["room_id"] for entry in row["evidence"]["sources"]}, {first.project_room.room_id, second.project_room.room_id})

    def test_day_preserves_safe_subtotal_across_room_coverage_and_physical_overlap(self):
        self.day_budget(self.start.date(), manual=True)
        other = self.extra_link()
        first = self.session("day-partial-a")
        complete = self.session("day-complete-b", link=other)
        self.interval(first, self.capture(first, "half-covered", amount="5", end=self.start + timedelta(hours=2)))
        self.interval(complete, self.capture(complete, "covered-other-room", amount="25"))
        before = self.report("DAY")["items"][0]
        self.assertEqual((before["confirmed_gsv_subtotal"], before["actual_gsv"], before["status_code"]),
                         (Decimal("30"), None, "INCOMPLETE_COVERAGE"))
        self.assertEqual(before["evidence"]["target_basis_code"], "MANUAL")

        # 同一个物理房间的另一个项目关联也不能绕过实播时段重叠检查。
        duplicate_link = self.extra_link(same_physical_room=True)
        overlap = self.session("overlapping-physical-room", link=duplicate_link)
        self.interval(overlap, self.capture(overlap, "overlapping-gsv", amount="800"))
        changed = self.report("DAY")["items"][0]
        self.assertEqual((changed["confirmed_gsv_subtotal"], changed["actual_gsv"], changed["completion_percent"], changed["status_code"]),
                         (Decimal("25"), None, None, "OVERLAP"))
        suspect = next(item for item in changed["evidence"]["rooms"] if item["room_id"] == self.link.room_id)
        self.assertEqual(suspect["project_room_ids"], [self.link.pk, duplicate_link.pk])
        self.assertEqual(suspect["status_code"], "OVERLAP")

    def test_day_exposes_no_live_evidence_and_blocks_undated_later_session(self):
        day = self.start.date()
        self.day_budget(day)
        with patch("apps.pm.services.business_days.timezone.localdate", return_value=day):
            absence = record_business_day_review(project_id=self.project.pk, business_date=day, decision_code="NO_LIVE",
                                                 basis="核对各房间无实播", request_key="target-day-absence")
        row = self.report("DAY")["items"][0]
        self.assertEqual((row["status_code"], row["actual_gsv"], row["confirmed_gsv_subtotal"], row["completion_percent"]),
                         ("NO_LIVE_CONFIRMED", None, None, None))
        self.assertEqual(row["evidence"]["no_live_review"]["id"], absence["id"])
        unknown = self.session("newly-registered-unassigned", confirm=False)
        later = self.report("DAY")["items"][0]
        self.assertEqual((later["status_code"], later["actual_gsv"]), ("PENDING_ACTIVITY", None))
        self.assertEqual(later["evidence"]["blocking_session_ids"], [unknown.pk])
        self.assertEqual(later["evidence"]["no_live_review"]["status_code"], "STALE")

    def test_day_uses_confirmed_zero_only_after_exact_direct_room_source_is_adopted(self):
        day = self.start.date()
        self.day_budget(day, manual=True)
        session = self.session("room-day-capture")
        capture = confirm_metric_capture(record_metric_capture(
            project_id=self.project.pk, project_room_id=self.link.pk, scope_code="ROOM_DAY", business_date=day,
            reading_kind_code="INTERVAL", source_record_key="direct-room-day", source_version_key="V1",
            captured_at=session.actual_end_at, coverage_start_at=session.actual_start_at, coverage_end_at=session.actual_end_at,
            gsv="0",
        ).pk)
        before = self.report("DAY")["items"][0]
        self.assertEqual((before["status_code"], before["actual_gsv"]), ("NO_GSV_SOURCE", None))
        self.interval(session, capture)

        factory = RequestFactory()
        request = factory.get("/preview", {"project_id": self.project.pk, "period_month": self.month.isoformat(), "dimension": "DAY"})
        with CaptureQueriesContext(connection) as captured:
            payload = json.loads(target_gsv_comparison.__wrapped__(request).content)
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in captured))
        row = payload["items"][0]
        self.assertEqual((row["status_code"], row["actual_gsv"], row["completion_percent"]), ("COMPLETE", "0.000000", "0.00"))
        self.assertEqual(row["evidence"]["sources"][0]["gsv_capture_id"], capture.pk)

    def test_day_reports_ambiguous_duplicate_targets_without_adopting_amounts(self):
        day = self.start.date()
        target = self.day_budget(day, manual=True)
        TargetBreakdown.objects.create(monthly_target=target, line_no=2, target_scope_code="DAY", business_date=day,
                                       metric_code="GSV", target_value=Decimal("300"))
        rows = self.report("DAY")["items"]
        self.assertEqual([row["status_code"] for row in rows], ["SCOPE_NON_UNIQUE", "SCOPE_NON_UNIQUE"])
        self.assertTrue(all(row["actual_gsv"] is None for row in rows))
