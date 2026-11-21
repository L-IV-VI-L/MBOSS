"""覆盖确认读数、区间差量与个人归因的正常及更正路径。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.metrics_models import MetricCapture, PerformanceAttribution, SessionMetric
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import (
    confirm_metric_capture,
    confirm_performance_attribution,
    confirm_session_metric,
    create_metric_definition,
    list_operating_reviews,
    record_metric_capture,
    record_performance_attribution,
    record_session_metric,
    with_current_metric_capture,
    with_current_performance_attribution,
    with_current_session_metric,
)
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
)


class MetricServicesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 11, 1)
        cls.business_day = date(2026, 11, 3)
        cls.start = datetime(2026, 11, 3, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.end = cls.start + timedelta(hours=1)
        department = Department.objects.create(code="metrics", name="运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, create_request_key="metric-client",
            create_request_fingerprint="a" * 64, name="指标客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="metric-project", create_request_fingerprint="b" * 64, name="指标品牌",
            department=department, starts_on=cls.month,
        )
        ProjectVersion.objects.create(
            project=cls.project, revision_no=1, effective_from_at=cls.start - timedelta(days=2), department=department,
            department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        room = LiveRoom.objects.create(room_code="11", name="指标直播间")
        cls.room = ProjectRoom.objects.create(
            project=cls.project, room=room, valid_from=cls.month, status_code=ConfirmationStatus.CONFIRMED,
            confirmed_at=timezone.now(),
        )
        cls.session = confirm_live_session(record_live_session(
            project_room_id=cls.room.pk, session_key="metric-session", actual_start_at=cls.start,
            actual_end_at=cls.end, business_date=cls.business_day,
        ).pk)
        employee = Employee.objects.create(full_name="指标主播")
        member = record_project_member(
            project_id=cls.project.pk, project_room_id=cls.room.pk, employee_id=employee.pk,
            role_code="HOST", valid_from=cls.month,
        )
        cls.participant = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=employee.pk, role_code="HOST", member_id=member.pk,
            joined_at=cls.start, left_at=cls.end, performance_share="0.6",
        ).pk)

    def _capture(self, key, *, start=None, end=None, kind="INTERVAL", version="v1", **values):
        return record_metric_capture(**{
            "project_id": self.project.pk, "scope_code": "SESSION", "session_id": self.session.pk,
            "source_record_key": key, "source_version_key": version, "reading_kind_code": kind,
            "coverage_start_at": self.start if start is None else start,
            "coverage_end_at": self.end if end is None else end,
            "captured_at": self.end + timedelta(minutes=5), **values,
        })

    def _metric(self, capture, **options):
        return record_session_metric(**{
            "session_id": self.session.pk, "interval_start_at": self.start, "interval_end_at": self.end,
            "end_capture_id": capture.pk, **options,
        })

    def _revision(self, original, **fields):
        shared = {
            "supersedes": original, "revision_no": original.revision_no + 1, "correction_reason": "复核原实播记录",
            "status_code": ConfirmationStatus.DRAFT,
        }
        if isinstance(original, LiveSession):
            return LiveSession.objects.create(**(shared | {
                "project_room_id": original.project_room_id, "project_version_id": original.project_version_id,
                "session_key": original.session_key, "business_date": original.business_date,
                "actual_start_at": original.actual_start_at, "actual_end_at": original.actual_end_at,
                "duration_seconds": original.duration_seconds,
            } | fields))
        return LiveParticipant.objects.create(**(shared | {
            "participant_key": original.participant_key, "session_id": original.session_id,
            "employee_id": original.employee_id, "member_id": original.member_id, "role_code": original.role_code,
            "joined_at": original.joined_at, "left_at": original.left_at, "duration_seconds": original.duration_seconds,
            "performance_share": original.performance_share,
        } | fields))

    @staticmethod
    def _confirm_fact(row):
        # 本组只验证指标边界，用真实版本行模拟实播确认写入。
        type(row).objects.filter(pk=row.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())

    def _room_day_capture(self):
        return confirm_metric_capture(self._capture(
            "room-day-values", scope_code="ROOM_DAY", session_id=None, project_room_id=self.room.pk,
            business_date=self.business_day, gmv="100", gsv="90",
        ).pk)

    def _adopted_chain(self):
        capture = confirm_metric_capture(self._capture("room-values", gmv="100", gsv="90").pk)
        personal = confirm_metric_capture(self._capture(
            "person-values", scope_code="PARTICIPANT", live_participant_id=self.participant.pk, gsv="30",
        ).pk)
        metric = confirm_session_metric(self._metric(capture).pk)
        attribution_fields = {"live_participant_id": self.participant.pk, "session_metric_id": metric.pk,
                              "attribution_method_code": "HOST_SHARE", "gsv_source_capture_id": personal.pk}
        attribution = confirm_performance_attribution(record_performance_attribution(**attribution_fields).pk)
        return capture, personal, metric, attribution, attribution_fields

    def test_session_correction_blocks_new_adoption_but_preserves_replays_and_frees_same_interval(self):
        capture, personal, metric, attribution, attribution_fields = self._adopted_chain()
        room_day = self._room_day_capture()
        draft_capture = self._capture("unconfirmed-capture", gmv="15")
        draft_metric = self._metric(capture, reported_roi="2", roi_source_reference="录入区间 ROI",
                                    supersedes_id=metric.pk, correction_reason="待复核区间")
        draft_attribution = record_performance_attribution(
            **attribution_fields, attributed_ad_spend="0", attribution_note="待复核归因",
            supersedes_id=attribution.pk, correction_reason="待复核归因",
        )
        corrected_session = self._revision(self.session)
        self.assertTrue(with_current_performance_attribution(PerformanceAttribution.objects.filter(pk=attribution.pk)).exists())
        self.assertEqual(list_operating_reviews(project_id=self.project.pk, limit=30), [])

        self._confirm_fact(corrected_session)
        self.assertEqual(list(with_current_metric_capture(MetricCapture.objects.all())), [room_day])
        self.assertFalse(with_current_session_metric(SessionMetric.objects.all()).exists())
        self.assertFalse(with_current_performance_attribution(PerformanceAttribution.objects.all()).exists())
        for operation, record in (
            (confirm_metric_capture, draft_capture), (confirm_session_metric, draft_metric),
            (confirm_performance_attribution, draft_attribution),
        ):
            with self.assertRaisesMessage(ValidationError, "当前已确认的实播场次"):
                operation(record.pk)
        with self.assertRaisesMessage(ValidationError, "当前已确认的实播场次"):
            self._capture("new-old-scope", gmv="25")
        with self.assertRaisesMessage(ValidationError, "当前已确认的实播场次"):
            self._metric(capture, reported_roi="3", roi_source_reference="录入新来源")
        with self.assertRaisesMessage(ValidationError, "当前已确认的实播场次"):
            record_performance_attribution(**attribution_fields, attribution_note="新登记")

        self.assertEqual(self._capture("room-values", gmv="100", gsv="90").pk, capture.pk)
        self.assertEqual(self._metric(capture).pk, metric.pk)
        self.assertEqual(record_performance_attribution(**attribution_fields).pk, attribution.pk)
        for operation, row in ((confirm_metric_capture, personal), (confirm_session_metric, metric),
                               (confirm_performance_attribution, attribution)):
            self.assertEqual(operation(row.pk).pk, row.pk)
        self.assertEqual(set(list_operating_reviews(project_id=self.project.pk, limit=30)), {
            ("captures", capture.pk, None, "LIVE_FACT_SUPERSEDED"),
            ("captures", personal.pk, None, "LIVE_FACT_SUPERSEDED"),
            ("captures", draft_capture.pk, None, "LIVE_FACT_SUPERSEDED"),
            ("metrics", draft_metric.pk, None, "LIVE_FACT_SUPERSEDED"),
            ("attributions", draft_attribution.pk, None, "LIVE_FACT_SUPERSEDED"),
        })
        with self.assertRaisesMessage(ValidationError, "区间读数须属于本实播"):
            self._metric(capture, session_id=corrected_session.pk)
        replacement = confirm_session_metric(self._metric(room_day, session_id=corrected_session.pk).pk)
        self.assertEqual(replacement.session_id, corrected_session.pk)
        self.assertEqual(replacement.end_capture_id, room_day.pk)
        self.assertEqual(SessionMetric.objects.get(pk=metric.pk).session_id, self.session.pk)
        self.assertEqual(PerformanceAttribution.objects.get(pk=attribution.pk).live_participant_id, self.participant.pk)

    def test_participant_correction_keeps_public_interval_and_excludes_old_share_from_new_total(self):
        capture, personal, metric, attribution, attribution_fields = self._adopted_chain()
        room_day = self._room_day_capture()
        controller = Employee.objects.create(full_name="独立场控")
        member = record_project_member(
            project_id=self.project.pk, project_room_id=self.room.pk, employee_id=controller.pk,
            role_code="CONTROL", valid_from=self.month,
        )
        unrelated_participant = confirm_live_participant(record_live_participant(
            session_id=self.session.pk, employee_id=controller.pk, role_code="CONTROL", member_id=member.pk,
            joined_at=self.start, left_at=self.end,
        ).pk)
        other_reading = confirm_metric_capture(self._capture(
            "control-values", scope_code="PARTICIPANT", live_participant_id=unrelated_participant.pk, gsv="5",
        ).pk)
        other_attribution = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=unrelated_participant.pk, session_metric_id=metric.pk, attribution_method_code="MANUAL",
            gsv_source_capture_id=other_reading.pk,
        ).pk)
        draft = self._revision(self.participant, performance_share="0.8")
        self.assertTrue(with_current_metric_capture(MetricCapture.objects.filter(pk=personal.pk)).exists())
        self._confirm_fact(draft)

        self.assertCountEqual(list(with_current_metric_capture(MetricCapture.objects.all())), [capture, room_day, other_reading])
        self.assertEqual(list(with_current_session_metric(SessionMetric.objects.all())), [metric])
        self.assertEqual(list(with_current_performance_attribution(PerformanceAttribution.objects.all())), [other_attribution])
        with self.assertRaisesMessage(ValidationError, "当前已确认的实际参与段"):
            self._capture("new-source-old-person", scope_code="PARTICIPANT", live_participant_id=self.participant.pk, gsv="42")
        with self.assertRaisesMessage(ValidationError, "当前已确认的实际参与段"):
            record_performance_attribution(**attribution_fields, attribution_note="新登记")
        self.assertEqual(record_performance_attribution(**attribution_fields).pk, attribution.pk)
        new_personal = confirm_metric_capture(self._capture(
            "new-person-values", scope_code="PARTICIPANT", live_participant_id=draft.pk, gsv="42",
        ).pk)
        new_attribution = confirm_performance_attribution(record_performance_attribution(**(attribution_fields | {
            "live_participant_id": draft.pk, "gsv_source_capture_id": new_personal.pk,
        })).pk)
        self.assertEqual((new_attribution.attributed_gmv, new_attribution.attributed_gsv), (Decimal(80), Decimal(42)))
        self.assertCountEqual(list(with_current_performance_attribution(PerformanceAttribution.objects.all())),
                              [new_attribution, other_attribution])
        self.assertEqual(set(list_operating_reviews(project_id=self.project.pk, limit=30)), {
            ("captures", personal.pk, None, "LIVE_FACT_SUPERSEDED"),
            ("attributions", attribution.pk, None, "LIVE_FACT_SUPERSEDED"),
        })

    def test_capture_replay_preserves_typed_values_and_conflicts_require_revision(self):
        definition = create_metric_definition(
            metric_code="viewers", name="观看人数", unit_code="PERSON", value_kind_code="INTEGER", definition_version="v1",
        )
        values = [{"metric_definition_id": definition.pk, "raw_label": "观看人数", "raw_value": "0", "value": 0}]
        capture = self._capture("interval", gmv="100.100000", extension_values=values)
        self.assertEqual(self._capture("interval", gmv="100.1", extension_values=values).pk, capture.pk)
        self.assertEqual(capture.values.get().integer_value, 0)
        capture = confirm_metric_capture(capture.pk)
        with self.assertRaises(ValidationError):
            self._capture("interval", gmv="200", extension_values=values)
        amended = self._capture("interval", version="v2", gmv="200", supersedes_id=capture.pk, correction_reason="更正来源")
        self.assertEqual(amended.supersedes_id, capture.pk)
        self.assertEqual(amended.revision_no, 2)
        self.assertEqual(MetricCapture.objects.get(pk=capture.pk).gmv, Decimal("100.1"))

    def test_cumulative_requires_same_series_and_distinguishes_missing_and_reset(self):
        series_start = self.start - timedelta(hours=1)
        baseline = confirm_metric_capture(self._capture(
            "start", start=series_start, end=self.start, kind="CUMULATIVE", series_key="series", gmv="100", ad_spend="10",
        ).pk)
        end = confirm_metric_capture(self._capture(
            "end", start=series_start, kind="CUMULATIVE", series_key="series", gmv="180", ad_spend="10", gsv="30",
        ).pk)
        pending = self._metric(end)
        self.assertEqual(pending.status_code, ConfirmationStatus.INCOMPLETE)
        self.assertEqual(pending.calculation_snapshot["reason"], "MISSING_BASELINE")
        with self.assertRaises(ValidationError):
            confirm_session_metric(pending.pk)
        interval = self._metric(end, baseline_capture_id=baseline.pk, supersedes_id=pending.pk, correction_reason="补齐基线")
        interval = confirm_session_metric(interval.pk)
        self.assertEqual((interval.gmv, interval.ad_spend, interval.gsv), (Decimal(80), Decimal(0), None))
        self.assertIsNone(interval.roi)
        incompatible = confirm_metric_capture(self._capture(
            "other", start=series_start, kind="CUMULATIVE", series_key="other", gmv="160",
        ).pk)
        with self.assertRaises(ValidationError):
            self._metric(incompatible, baseline_capture_id=baseline.pk, supersedes_id=interval.pk, correction_reason="重算")
        reset = confirm_metric_capture(self._capture(
            "reset", start=series_start, kind="CUMULATIVE", series_key="series", gmv="10",
        ).pk)
        pending_reset = self._metric(reset, baseline_capture_id=baseline.pk, supersedes_id=interval.pk, correction_reason="核对重置")
        self.assertEqual(pending_reset.calculation_snapshot["reason"], "COUNTER_RESET")
        self.assertIsNone(pending_reset.gmv)

    def test_personal_gsv_requires_confirmed_matching_source_and_keeps_old_version(self):
        capture = confirm_metric_capture(self._capture("session-values", gmv="100", gsv="90").pk)
        metric = confirm_session_metric(self._metric(capture).pk)
        fields = {"live_participant_id": self.participant.pk, "session_metric_id": metric.pk, "attribution_method_code": "HOST_SHARE"}
        initial = record_performance_attribution(**fields)
        self.assertEqual(record_performance_attribution(**fields).pk, initial.pk)
        initial = confirm_performance_attribution(initial.pk)
        self.assertEqual(initial.attributed_gmv, Decimal(60))
        self.assertIsNone(initial.attributed_gsv)
        with self.assertRaises(ValidationError):
            record_performance_attribution(**fields, gsv_source_capture_id=capture.pk, supersedes_id=initial.pk, correction_reason="核对")
        own_capture = confirm_metric_capture(self._capture(
            "host-gsv", scope_code="PARTICIPANT", live_participant_id=self.participant.pk, gsv="42.12",
        ).pk)
        revised = record_performance_attribution(
            **fields, gsv_source_capture_id=own_capture.pk, supersedes_id=initial.pk, correction_reason="补充本人已确认 GSV",
        )
        revised = confirm_performance_attribution(revised.pk)
        self.assertEqual((revised.attributed_gsv, revised.gsv_source_capture_id), (Decimal("42.12"), own_capture.pk))
        self.assertEqual(revised.supersedes_id, initial.pk)
        initial.refresh_from_db()
        self.assertIsNone(initial.attributed_gsv)
