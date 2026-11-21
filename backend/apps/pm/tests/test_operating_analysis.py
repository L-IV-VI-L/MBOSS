"""联验实播分析的比较范围、覆盖缺口及更正来源。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.metrics_models import PerformanceAttribution
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric,
    record_metric_capture, record_performance_attribution, record_session_metric,
)
from apps.pm.services.operating_analysis import get_operating_analysis
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
)


ANALYSIS_URL = "/api/preview/project-overview/operating-analysis/"


class OperatingAnalysisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = date(2026, 11, 3)
        month = cls.day.replace(day=1)
        cls.start = datetime(2026, 11, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
        department = Department.objects.create(code="analysis", name="分析运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=month, sequence_no=1, create_request_key="analysis-client",
            create_request_fingerprint="a" * 64, name="对比客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=month, sequence_no=1,
            create_request_key="analysis-project", create_request_fingerprint="b" * 64,
            name="对比项目", department=department, starts_on=month,
        )
        ProjectVersion.objects.create(
            project=cls.project, revision_no=1, effective_from_at=cls.start - timedelta(days=2),
            department=department, department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )

    def _room(self, key, *, valid_from=None, valid_to=None):
        room = LiveRoom.objects.create(room_code=key, name=f"{key} 直播间")
        link = ProjectRoom.objects.create(
            project=self.project, room=room, valid_from=valid_from or self.project.starts_on, valid_to=valid_to,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        return room, link

    def _activity(self, key, *, hours=1, start=None, business_day=None, employee=None):
        room, link = self._room(key)
        start = start or self.start
        session = confirm_live_session(record_live_session(
            project_room_id=link.pk, session_key=f"analysis-{key}", actual_start_at=start,
            actual_end_at=start + timedelta(hours=hours), business_date=business_day or self.day,
        ).pk)
        employee = employee or Employee.objects.create(full_name=f"{key} 主播")
        member = record_project_member(
            project_id=self.project.pk, project_room_id=link.pk, employee_id=employee.pk,
            role_code="HOST", valid_from=self.project.starts_on,
        )
        participant = confirm_live_participant(record_live_participant(
            session_id=session.pk, employee_id=employee.pk, role_code="HOST", member_id=member.pk,
            joined_at=session.actual_start_at, left_at=session.actual_end_at, performance_share="1",
        ).pk)
        return room, session, participant

    def _capture(self, session, key, *, participant=None, end=None, previous=None, confirm=True, **values):
        end = end or session.actual_end_at
        fields = {"supersedes_id": previous.pk, "correction_reason": "复核来源"} if previous else {}
        capture = record_metric_capture(
            project_id=self.project.pk, scope_code="PARTICIPANT" if participant else "SESSION",
            session_id=session.pk, live_participant_id=participant.pk if participant else None,
            reading_kind_code="INTERVAL", source_record_key=key, source_version_key="v2" if previous else "v1",
            captured_at=end + timedelta(minutes=5), coverage_start_at=session.actual_start_at, coverage_end_at=end,
            **fields, **values,
        )
        return confirm_metric_capture(capture.pk) if confirm else capture

    def _interval(self, session, capture, previous=None):
        fields = {"supersedes_id": previous.pk, "correction_reason": "复核区间"} if previous else {}
        return confirm_session_metric(record_session_metric(
            session_id=session.pk, interval_start_at=session.actual_start_at, interval_end_at=capture.coverage_end_at,
            end_capture_id=capture.pk, **fields,
        ).pk)

    def _attribution(self, participant, interval, personal=None, previous=None):
        fields = {"supersedes_id": previous.pk, "correction_reason": "复核个人归因"} if previous else {}
        return confirm_performance_attribution(record_performance_attribution(
            live_participant_id=participant.pk, session_metric_id=interval.pk, attribution_method_code="HOST_SHARE",
            gsv_source_capture_id=personal.pk if personal else None, **fields,
        ).pk)

    def _report(self, **changes):
        filters = {
            "project_id": self.project.pk, "start_on": self.day, "end_on": self.day,
            "dimension": "ROOM", "metric_code": "GSV", "order_code": "HOURLY",
        }
        return get_operating_analysis(**(filters | changes))

    def test_comparison_requires_complete_coverage_and_preserves_explicit_zero(self):
        for key, hours, room_gsv, personal_gsv in (
            ("A", 2, "200", "100"), ("B", 1, "100", None), ("C", 1, "0", "0"), ("D", 1, "70", "50"),
        ):
            _, session, participant = self._activity(key, hours=hours)
            end = session.actual_start_at + timedelta(minutes=30) if key == "D" else session.actual_end_at
            room_capture = self._capture(session, f"room-{key}", end=end, gsv=room_gsv, gmv="1000")
            interval = self._interval(session, room_capture)
            own = self._capture(session, f"host-{key}", participant=participant, end=end, gsv=personal_gsv) if personal_gsv is not None else None
            self._attribution(participant, interval, own)

        room_report = self._report()
        rooms = room_report["items"]
        self.assertEqual([row["rank"] for row in rooms], [1, 1, 2, None])
        self.assertEqual([row["hourly_amount"] for row in rooms], [Decimal("100"), Decimal("100"), Decimal("0"), None])
        self.assertEqual(room_report["benchmark"], Decimal("75.00"))
        self.assertEqual(room_report["eligible_count"], 3)
        self.assertEqual((rooms[-1]["amount"], rooms[-1]["covered_seconds"], rooms[-1]["active_seconds"]), (Decimal(70), 1800, 3600))

        host_report = self._report(dimension="HOST")
        hosts = {row["name"]: row for row in host_report["items"]}
        self.assertEqual(host_report["benchmark"], Decimal("33.33"))
        self.assertEqual(hosts["A 主播"]["hourly_amount"], Decimal("50.00"))
        self.assertIsNone(hosts["B 主播"]["amount"])
        self.assertEqual(hosts["C 主播"]["hourly_amount"], Decimal("0.00"))
        self.assertEqual(hosts["D 主播"]["status"], "INCOMPLETE")
        by_gmv = self._report(dimension="HOST", metric_code="GMV", order_code="NAME")
        self.assertEqual(by_gmv["eligible_count"], 3)
        self.assertTrue(all(row["rank"] is None for row in by_gmv["items"]))

    def test_host_analysis_excludes_replaced_participant_and_does_not_move_personal_source(self):
        _, session, original = self._activity("P")
        interval = self._interval(session, self._capture(session, "participation-room", gsv="75"))
        personal = self._capture(session, "participation-personal", participant=original, gsv="40")
        self._attribution(original, interval, personal)
        employee = Employee.objects.create(full_name="实际主播")
        replacement = LiveParticipant.objects.create(
            session=session, employee=employee, role_code="HOST", participant_key=original.participant_key,
            revision_no=2, supersedes=original, correction_reason="核对实际主播",
            joined_at=original.joined_at, left_at=original.left_at,
        )
        self.assertEqual(self._report(dimension="HOST")["items"][0]["amount"], Decimal(40))
        LiveParticipant.objects.filter(pk=replacement.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        self.assertIsNone(self._report(dimension="HOST", subject_id=original.employee_id))
        detail = self._report(dimension="HOST", subject_id=employee.pk)
        self.assertEqual(detail["activities"][0]["participant_id"], replacement.pk)
        self.assertEqual(detail["sources"], [])
        self.assertIsNone(detail["item"]["amount"])
        self.assertEqual(self._report()["items"][0]["amount"], Decimal(75))

    def test_history_uses_confirmed_versions_and_shows_superseded_sources_until_recalculated(self):
        room, session, participant = self._activity("A")
        original = self._capture(session, "room", gmv="100", gsv="90")
        interval = self._interval(session, original)
        personal = self._capture(session, "host", participant=participant, gsv="42")
        attribution = self._attribution(participant, interval, personal)

        revised_personal = self._capture(
            session, "host", participant=participant, gsv="60", previous=personal, confirm=False,
        )
        filters = {"dimension": "HOST", "subject_id": participant.employee_id}
        self.assertEqual(self._report(**filters)["item"]["amount"], Decimal(42))
        confirm_metric_capture(revised_personal.pk)
        stale = self._report(**filters)
        self.assertIsNone(stale["item"]["hourly_amount"])
        self.assertEqual(stale["sources"][0]["status"], "SOURCE_SUPERSEDED")
        self.assertEqual(stale["sources"][0]["personal_gsv_capture"]["id"], personal.pk)
        self.assertEqual(self._report(**filters, metric_code="GMV")["item"]["amount"], Decimal(100))
        next_attribution = self._attribution(participant, interval, revised_personal, attribution)
        self.assertEqual(self._report(**filters)["item"]["amount"], Decimal(60))

        revised_room = self._capture(session, "room", gmv="120", gsv="110", previous=original)
        self.assertEqual(self._report(subject_id=room.pk)["sources"][0]["status"], "SOURCE_SUPERSEDED")
        new_interval = self._interval(session, revised_room, interval)
        self.assertEqual(self._report(subject_id=room.pk)["item"]["hourly_amount"], Decimal(110))
        self.assertEqual(self._report(**filters)["sources"][0]["status"], "METRIC_SUPERSEDED")
        new_attribution = self._attribution(participant, new_interval, revised_personal, next_attribution)
        restored = self._report(**filters)["sources"][0]
        self.assertEqual((restored["metric_revision"], restored["attribution_revision"]), (2, 3))
        self.assertEqual(restored["attribution_id"], new_attribution.pk)
        self.assertEqual(PerformanceAttribution.objects.get(pk=attribution.pk).gsv_source_capture_id, personal.pk)

    def test_cross_midnight_uses_recorded_business_day_and_overlapping_host_is_unranked(self):
        start = self.start.replace(hour=23)
        _, first, participant = self._activity("A", hours=2, start=start)
        _, second, overlap = self._activity("B", start=start + timedelta(minutes=30), employee=participant.employee)
        for key, session, host in (("a", first, participant), ("b", second, overlap)):
            interval = self._interval(session, self._capture(session, f"room-{key}", gmv="100"))
            self._attribution(host, interval, self._capture(session, f"host-{key}", participant=host, gsv="50"))
        rows = self._report(dimension="HOST")["items"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["active_seconds"], rows[0]["status"]), (7200, "OVERLAP"))
        self.assertIsNone(rows[0]["amount"])
        self.assertIsNone(rows[0]["rank"])
        tomorrow = self.day + timedelta(days=1)
        self.assertEqual(self._report(dimension="HOST", start_on=tomorrow, end_on=tomorrow)["items"], [])

    def test_room_scope_includes_no_records_and_blocks_only_affected_rates(self):
        complete_room, complete, _ = self._activity("complete")
        self._interval(complete, self._capture(complete, "complete-gsv", gsv="0"))
        partly_known, known, _ = self._activity("partly-known")
        self._interval(known, self._capture(known, "known-gsv", gsv="125.123456"))
        pending = record_live_session(
            project_room_id=known.project_room_id, session_key="analysis-pending",
            actual_start_at=self.start + timedelta(hours=1), actual_end_at=self.start + timedelta(hours=2), business_date=self.day,
        )
        no_records, _ = self._room("no-records")
        undated_room, undated_link = self._room("undated")
        undated = record_live_session(
            project_room_id=undated_link.pk, session_key="analysis-undated",
            actual_start_at=self.start.replace(hour=23) - timedelta(days=1),
            actual_end_at=self.start.replace(hour=1),
        )
        self._room("expired", valid_to=self.day)
        self._room("future", valid_from=self.day + timedelta(days=1))

        first = self._report()
        rooms = {row["id"]: row for row in first["items"]}
        self.assertEqual(set(rooms), {complete_room.pk, partly_known.pk, no_records.pk, undated_room.pk})
        self.assertEqual(rooms[complete_room.pk]["rank"], 1)
        self.assertEqual(rooms[complete_room.pk]["hourly_amount"], Decimal(0))
        self.assertEqual(rooms[complete_room.pk]["issues"], [])
        self.assertEqual(first["eligible_count"], 1)
        self.assertIsNone(rooms[partly_known.pk]["hourly_amount"])
        self.assertIsNone(rooms[partly_known.pk]["rank"])
        self.assertEqual(rooms[partly_known.pk]["amount"], Decimal("125.123456"))
        self.assertEqual(rooms[partly_known.pk]["issues"], ["PENDING_SESSION"])
        self.assertIsNone(rooms[no_records.pk]["amount"])
        self.assertEqual(rooms[no_records.pk]["issues"], ["NO_RECORDED_SESSION"])
        self.assertEqual(rooms[undated_room.pk]["issues"], ["UNASSIGNED_BUSINESS_DAY"])
        self.assertEqual(rooms[undated_room.pk]["blocking_session_count"], 1)
        self.assertEqual(self._report(subject_id=partly_known.pk)["blockers"][0]["session_id"], pending.pk)
        undated_fact = self._report(subject_id=undated_room.pk)["blockers"][0]
        self.assertEqual(undated_fact["session_id"], undated.pk)
        self.assertIsNone(undated_fact["business_date"])
        self.assertEqual(self._report(subject_id=no_records.pk)["blockers"], [])

        confirmed = confirm_live_session(pending.pk)
        self.assertEqual(self._report(subject_id=partly_known.pk)["item"]["issues"], ["INCOMPLETE_COVERAGE"])
        self._interval(confirmed, self._capture(confirmed, "pending-confirmed-gsv", gsv="74.876544"))
        after = {row["id"]: row for row in self._report()["items"]}
        self.assertEqual(after[partly_known.pk]["amount"], Decimal(200))
        self.assertEqual(after[partly_known.pk]["hourly_amount"], Decimal(100))
        self.assertEqual(after[partly_known.pk]["rank"], 1)
        self.assertEqual(after[complete_room.pk]["rank"], 2)
        self.assertIsNone(after[undated_room.pk]["rank"])

    def test_room_overlap_preserves_only_safe_confirmed_subtotal(self):
        room, first, _ = self._activity("overlap")
        self._interval(first, self._capture(first, "overlapping-gsv", gsv="100"))
        second = confirm_live_session(record_live_session(
            project_room_id=first.project_room_id, session_key="analysis-overlap-second",
            actual_start_at=self.start + timedelta(minutes=30), actual_end_at=self.start + timedelta(minutes=90),
            business_date=self.day,
        ).pk)
        safe = confirm_live_session(record_live_session(
            project_room_id=first.project_room_id, session_key="analysis-safe-third",
            actual_start_at=self.start + timedelta(hours=2), actual_end_at=self.start + timedelta(hours=3),
            business_date=self.day,
        ).pk)
        self._interval(safe, self._capture(safe, "unrelated-gsv", gsv="50.123456"))

        detail = self._report(subject_id=room.pk)
        item = detail["item"]
        self.assertEqual(item["status"], "OVERLAP")
        self.assertEqual(item["issues"], ["OVERLAP"])
        self.assertEqual(item["blocking_session_count"], 2)
        self.assertEqual(item["amount"], Decimal("50.123456"))
        self.assertIsNone(item["hourly_amount"])
        self.assertEqual([row["session_id"] for row in detail["blockers"]], [first.pk, second.pk])
        self.assertEqual({row["session_id"]: row["status"] for row in detail["sources"]},
                         {first.pk: "OVERLAP", safe.pk: "INCLUDED"})
        self.assertIsNone(self._report()["items"][0]["rank"])

    def test_analysis_url_isolated_and_validates_filters(self):
        room, session, _ = self._activity("A")
        self._interval(session, self._capture(session, "room-http", gsv="30"))
        query = {
            "project_id": self.project.pk, "start_on": self.day.isoformat(), "end_on": self.day.isoformat(),
            "dimension": "ROOM", "metric": "GSV", "order": "HOURLY",
        }
        self.assertEqual(self.client.get(ANALYSIS_URL, query).status_code, 404)
        with override_settings(ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True):
            response = self.client.get(ANALYSIS_URL, query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["items"][0]["hourly_amount"], "30.00")
            detail = self.client.get(ANALYSIS_URL, query | {"subject_id": room.pk}).json()
            self.assertEqual(detail["sources"][0]["end_capture"]["record_key"], "room-http")
            self.assertEqual(detail["blockers"], [])
            self.assertEqual(detail["item"]["issues"], [])
            self.assertEqual(self.client.get(ANALYSIS_URL, query | {"subject_id": room.pk + 500}).status_code, 404)
            self.assertEqual(self.client.get(ANALYSIS_URL, query | {"dimension": "EMPLOYEE"}).status_code, 400)
            self.assertEqual(self.client.get(ANALYSIS_URL, query | {"end_on": "2027-02-04"}).status_code, 400)
            self.assertEqual(self.client.get(ANALYSIS_URL, query, REMOTE_ADDR="192.0.2.5").status_code, 404)
