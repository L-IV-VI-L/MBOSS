"""覆盖确认读数、区间差量与个人归因的正常及更正路径。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.metrics_models import MetricCapture
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import (
    confirm_metric_capture,
    confirm_performance_attribution,
    confirm_session_metric,
    create_metric_definition,
    record_metric_capture,
    record_performance_attribution,
    record_session_metric,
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
