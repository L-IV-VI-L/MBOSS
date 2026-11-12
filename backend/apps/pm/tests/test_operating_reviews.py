"""验证跨午夜的房间业务日、累计来源配对和更正后的复核。"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, MetricCapture, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric, is_current_performance_attribution,
    list_operating_reviews, record_metric_capture, record_performance_attribution, record_session_metric, revise_metric_capture,
)
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
)
from apps.pm.tests.operating_preview_urls import context, metric_captures, session_choices


@override_settings(TIME_ZONE="Asia/Shanghai")
class OperatingReviewTests(TestCase):
    """全部读数采用真实项目房间和已确认的实播关系。"""

    @classmethod
    def setUpTestData(cls):
        month = date(2026, 11, 1)
        cls.day = date(2026, 11, 3)
        cls.first = datetime(2026, 11, 3, 22, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.middle, cls.last = cls.first + timedelta(hours=2), cls.first + timedelta(hours=5)
        cls.counter_start = cls.first - timedelta(hours=12)
        department = Department.objects.create(code="room-day", name="运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=month, sequence_no=1, create_request_key="room-client",
            create_request_fingerprint="a" * 64, name="测试客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=month, sequence_no=1,
            create_request_key="room-project", create_request_fingerprint="b" * 64, name="测试品牌",
            department=department, starts_on=month,
        )
        ProjectVersion.objects.create(
            project=cls.project, revision_no=1, effective_from_at=cls.first - timedelta(days=1), department=department,
            department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
            project_status_code=cls.project.status_code, recorded_at=timezone.now(),
        )
        cls.room, cls.other_room = [
            ProjectRoom.objects.create(
                project=cls.project, room=LiveRoom.objects.create(room_code=str(number), name=f"测试直播间{number}"),
                valid_from=month, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
            ) for number in (1, 2)
        ]
        cls.session, cls.second_session = [
            confirm_live_session(record_live_session(
                project_room_id=cls.room.pk, session_key=f"room-session-{start.hour}", business_date=cls.day,
                actual_start_at=start, actual_end_at=end,
            ).pk) for start, end in ((cls.first, cls.middle), (cls.middle, cls.last))
        ]
        employee = Employee.objects.create(full_name="测试主播")
        member = record_project_member(
            project_id=cls.project.pk, employee_id=employee.pk, role_code="HOST",
            project_room_id=cls.room.pk, valid_from=month,
        )
        cls.participant = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=employee.pk, role_code="HOST", member_id=member.pk,
            joined_at=cls.first, left_at=cls.middle, performance_share="1",
        ).pk)

    def capture(self, key, at, value, **overrides):
        values = {
            "project_id": self.project.pk, "scope_code": "ROOM_DAY", "project_room_id": self.room.pk,
            "business_date": self.day, "source_record_key": key, "source_version_key": "1", "series_key": "daily",
            "captured_at": at, "reading_kind_code": "CUMULATIVE",
            "coverage_start_at": self.counter_start, "coverage_end_at": at, "gmv": value, "gsv": "1",
            **overrides,
        }
        return confirm_metric_capture(record_metric_capture(**values).pk)

    def metric(self, session, end, baseline=None, **kwargs):
        return record_session_metric(
            session_id=session.pk, interval_start_at=session.actual_start_at, interval_end_at=session.actual_end_at,
            end_capture_id=end.pk, baseline_capture_id=baseline.pk if baseline else None, **kwargs,
        )

    def review_rows(self):
        return list_operating_reviews(project_id=self.project.pk, limit=20)

    def test_room_day_capture_and_cross_midnight_choices_use_recorded_business_day(self):
        base = self.capture("读数A", self.first, "100")
        middle = self.capture("读数B", self.middle, "180")
        final = self.capture("读数C", self.last, "220")
        # 第二间房无实播，也能保留人工核对的房间业务日原始值。
        other = self.capture("其他房间", self.last, "220", project_room_id=self.other_room.pk)
        wrong_day = self.capture("其他业务日", self.last, "220", business_date=self.day + timedelta(days=1))
        wrong_series = self.capture("另一个序列", self.middle, "150", series_key="other")
        self.assertIsNone(other.session_id)
        self.assertEqual(middle.business_date, self.day)
        self.assertNotEqual(middle.captured_at.astimezone(ZoneInfo("Asia/Shanghai")).date(), middle.business_date)
        first_result = confirm_session_metric(self.metric(self.session, middle, base).pk)
        second_result = confirm_session_metric(self.metric(self.second_session, final, middle).pk)
        self.assertEqual((first_result.gmv, second_result.gmv), (Decimal(80), Decimal(40)))
        self.assertIsNone(first_result.gsv)
        for invalid_end, invalid_base in ((other, middle), (wrong_day, middle), (final, wrong_series)):
            with self.assertRaises(ValidationError):
                self.metric(self.second_session, invalid_end, invalid_base, supersedes_id=second_result.pk, correction_reason="反例")

        request = RequestFactory().get("/preview", {"project_id": self.project.pk, "session_id": self.second_session.pk})
        choices = json.loads(session_choices.__wrapped__(request).content)
        self.assertEqual(choices["session"]["business_date"], self.day.isoformat())
        self.assertTrue({base.pk, middle.pk, final.pk} <= {row["id"] for row in choices["captures"]})
        self.assertFalse({other.pk, wrong_day.pk} & {row["id"] for row in choices["captures"]})

    def test_confirmed_correction_marks_both_intervals_and_attribution_until_repaired(self):
        base = self.capture("读数A", self.first, "100")
        middle = self.capture("读数B", self.middle, "180")
        final = self.capture("读数C", self.last, "220")
        first = confirm_session_metric(self.metric(self.session, middle, base).pk)
        second = confirm_session_metric(self.metric(self.second_session, final, middle).pk)
        attribution = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=first.pk, attribution_method_code="HOST_SHARE",
        ).pk)
        self.assertTrue(is_current_performance_attribution(attribution))
        revision = dict(
            project_id=self.project.pk, capture_id=middle.pk, source_version_key="2", correction_reason="重核累计数据",
            captured_at=self.middle, reading_kind_code="CUMULATIVE", series_key="daily",
            coverage_start_at=self.counter_start, coverage_end_at=self.middle, gmv="190",
        )
        draft = revise_metric_capture(**revision)
        self.assertEqual(self.review_rows(), [])
        self.assertTrue(is_current_performance_attribution(attribution))
        newer = revise_metric_capture(**{**revision, "capture_id": draft.pk, "source_version_key": "3"})
        current = confirm_metric_capture(newer.pk)
        self.assertFalse(is_current_performance_attribution(attribution))
        self.assertEqual(set(self.review_rows()), {
            ("metrics", first.pk, first.pk, "SOURCE_SUPERSEDED"), ("metrics", second.pk, second.pk, "SOURCE_SUPERSEDED"),
            ("attributions", attribution.pk, attribution.pk, "SOURCE_SUPERSEDED"),
        })

        request = RequestFactory().get("/preview", {"project_id": self.project.pk})
        report = json.loads(context.__wrapped__(request).content)
        self.assertEqual({row["affected_id"] for row in report["reviews"] if row["kind"] == "metrics"}, {first.pk, second.pk})
        self.assertFalse(next(row for row in report["captures"] if row["id"] == middle.pk)["is_current"])
        first_new = confirm_session_metric(self.metric(
            self.session, current, base, supersedes_id=first.pk, correction_reason="确认更正的末读数",
        ).pk)
        second_new = confirm_session_metric(self.metric(
            self.second_session, final, current, supersedes_id=second.pk, correction_reason="确认更正的基线",
        ).pk)
        self.assertEqual((first_new.gmv, second_new.gmv), (Decimal(90), Decimal(30)))
        self.assertEqual(self.review_rows(), [("attributions", attribution.pk, attribution.pk, "SOURCE_SUPERSEDED")])
        revised = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=first_new.pk, attribution_method_code="HOST_SHARE",
            supersedes_id=attribution.pk, correction_reason="复核新版经营区间",
        ).pk)
        self.assertTrue(is_current_performance_attribution(revised))
        self.assertEqual(self.review_rows(), [])
        first.refresh_from_db()
        self.assertEqual((first.gmv, first.status_code), (Decimal(80), "CONFIRMED"))

    def test_missing_baseline_and_counter_reset_remain_pending(self):
        final = self.capture("读数B", self.middle, "90")
        missing = self.metric(self.session, final)
        self.assertEqual(self.review_rows(), [("metrics", missing.pk, missing.pk, "MISSING_BASELINE")])
        base = self.capture("读数A", self.first, "100")
        reset = self.metric(self.session, final, base, supersedes_id=missing.pk, correction_reason="补齐基线")
        self.assertEqual(self.review_rows(), [("metrics", reset.pk, reset.pk, "COUNTER_RESET")])
        with self.assertRaises(ValidationError):
            confirm_session_metric(reset.pk)

    def test_participant_source_revision_requires_only_personal_attribution_review(self):
        base = self.capture("读数A", self.first, "100")
        final = self.capture("读数B", self.middle, "180")
        metric = confirm_session_metric(self.metric(self.session, final, base).pk)
        source = confirm_metric_capture(record_metric_capture(
            project_id=self.project.pk, scope_code="PARTICIPANT", live_participant_id=self.participant.pk,
            source_record_key="个人来源", source_version_key="1", captured_at=self.middle,
            reading_kind_code="INTERVAL", coverage_start_at=self.first, coverage_end_at=self.middle, gsv="60",
        ).pk)
        attribution = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=metric.pk, attribution_method_code="MANUAL",
            gsv_source_capture_id=source.pk,
        ).pk)
        self.assertTrue(is_current_performance_attribution(attribution))
        current = confirm_metric_capture(revise_metric_capture(
            project_id=self.project.pk, capture_id=source.pk, source_version_key="2", correction_reason="核对个人 GSV",
            captured_at=self.middle, reading_kind_code="INTERVAL", coverage_start_at=self.first, coverage_end_at=self.middle, gsv="59",
        ).pk)
        self.assertEqual(self.review_rows(), [("attributions", attribution.pk, attribution.pk, "SOURCE_SUPERSEDED")])
        self.assertFalse(is_current_performance_attribution(attribution))
        new_attribution = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=metric.pk, attribution_method_code="MANUAL",
            gsv_source_capture_id=current.pk, supersedes_id=attribution.pk, correction_reason="采用新来源",
        ).pk)
        self.assertEqual((attribution.attributed_gsv, new_attribution.attributed_gsv), (Decimal(60), Decimal(59)))
        self.assertEqual(self.review_rows(), [])

    def test_correction_preserves_csv_identity_and_rejects_room_business_day_move(self):
        original = self.capture(
            "CSV 日读数", self.middle, "180", source_system_code="STANDARD_CSV", source_line_key="line-2",
            raw_payload={"record": "原始证据"}, parser_version="csv-v1",
        )
        request = RequestFactory().post("/preview", json.dumps({
            "project_id": self.project.pk, "supersedes_id": original.pk, "source_version_key": "2",
            "captured_at": "2026-11-04T00:00:00", "reading_kind_code": "CUMULATIVE",
            "coverage_start_at": "2026-11-03T10:00:00", "coverage_end_at": "2026-11-04T00:00:00",
            "series_key": "daily", "gmv": "182.123456", "correction_reason": "人工核对", "confirm": False,
        }), content_type="application/json")
        payload = json.loads(metric_captures.__wrapped__(request).content)
        revised = MetricCapture.objects.get(pk=payload["id"])
        self.assertEqual((revised.source_system_code, revised.source_line_key), ("STANDARD_CSV", "line-2"))
        self.assertEqual((revised.business_date, revised.raw_payload), (self.day, {"record": "原始证据"}))
        self.assertEqual((revised.gmv, revised.status_code), (Decimal("182.123456"), "DRAFT"))
        with self.assertRaises(ValidationError):
            self.capture(
                original.source_record_key, self.middle, "182", business_date=self.day + timedelta(days=1),
                source_system_code="STANDARD_CSV", source_line_key="line-2", source_version_key="3",
                supersedes_id=revised.pk, correction_reason="错误移归属",
            )
