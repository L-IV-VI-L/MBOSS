"""验证品牌日无实播证据、场次冲突及月报重查。"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import BusinessDayReview, Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.business_days import LiveActivityConflict, get_business_day_reviews, record_business_day_review
from apps.pm.services.metrics import confirm_metric_capture, confirm_session_metric, record_metric_capture, record_session_metric
from apps.pm.services.month_results import record_month_result
from apps.pm.services.operating_rollups import get_monthly_operating_rollup, record_operating_rollup
from apps.pm.services.operations import confirm_live_session, confirm_monthly_metric, record_live_session, record_monthly_metric
from apps.pm.tests.business_preview_urls import PreviewRequestError
from apps.pm.tests.monthly_metrics_preview_urls import business_day_reviews, monthly_metrics, rollup_evidence


@override_settings(TIME_ZONE="Asia/Shanghai")
class BusinessDayReviewTests(TestCase):
    """采用仅两天有效期的品牌区分已核无实播与空白业务日。"""

    @classmethod
    def setUpTestData(cls):
        cls.month = cls.first = date(2025, 2, 1)
        cls.last = date(2025, 2, 2)
        cls.zone = ZoneInfo("Asia/Shanghai")
        department = Department.objects.create(code="day-review", name="核对部门")
        client = Client.objects.create(
            client_code="C2025020001", code_month=cls.month, sequence_no=1,
            create_request_key="day-client", create_request_fingerprint="a" * 64, name="核对客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2025020001", code_month=cls.month, sequence_no=1,
            create_request_key="day-project", create_request_fingerprint="b" * 64,
            name="核对品牌", department=department, starts_on=cls.first, ends_on=cls.last,
        )
        cls.version = ProjectVersion.objects.create(
            project=cls.project, revision_no=1, department=department, department_name_snapshot=department.name,
            effective_from_at=datetime(2025, 2, 1, tzinfo=cls.zone), project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        cls.rooms = [ProjectRoom.objects.create(
            project=cls.project, room=LiveRoom.objects.create(room_code=str(number), name=f"核对直播间{number}"),
            valid_from=cls.first, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        ) for number in (1, 2)]

    def review(self, day, key, *, previous=None, decision="NO_LIVE", basis="运营核对当日全品牌排班及开播记录"):
        return record_business_day_review(
            project_id=self.project.pk, business_date=day, decision_code=decision, basis=basis, request_key=key,
            supersedes_id=previous["id"] if previous else None,
        )

    def context(self):
        return get_monthly_operating_rollup(project_id=self.project.pk, period_month=self.month)

    def draft(self, key, context=None):
        return record_operating_rollup(
            project_id=self.project.pk, project_version_id=self.version.pk, period_month=self.month,
            rollup_token=(context or self.context())["rollup_token"], source_record_key=key,
            review_reference="核对全品牌业务日结论",
        )

    def session(self, key, *, business_date=None, hour=23, duration=2):
        start = datetime(2025, 2, 1, hour, tzinfo=self.zone)
        return record_live_session(project_room_id=self.rooms[1].pk, session_key=key, business_date=business_date,
                                   actual_start_at=start, actual_end_at=start + timedelta(hours=duration))

    def history(self, day):
        return get_business_day_reviews(project_id=self.project.pk, business_date=day)

    def test_requires_explicit_full_coverage_to_suggest_a_zero_month(self):
        blank = self.context()
        self.assertEqual((blank["days_without_records"], blank["total_gmv"], blank["days"]), (2, None, []))
        first = self.review(self.first, "first-day")
        partial = self.context()
        self.assertEqual((partial["confirmed_no_live_days"], partial["days_without_records"], partial["total_gmv"]), (1, 1, None))
        self.assertEqual(partial["days"][0]["total_gmv"], "0.000000")
        with self.assertRaises(ValidationError):
            self.draft("not-full", partial)
        self.review(self.last, "last-day")
        complete = self.context()
        self.assertTrue(complete["is_ready"])
        self.assertEqual((complete["live_duration_seconds"], complete["total_gmv"], complete["total_ad_spend"]),
                         (0, "0.000000", "0.000000"))
        row = confirm_monthly_metric(self.draft("full", complete).pk)
        self.assertEqual((row.total_gmv, row.total_ad_spend, row.final_gsv), (Decimal(0), Decimal(0), None))
        self.assertEqual(row.input_manifest["rollup"]["days"][0]["no_live_review"], first)

    def test_versioned_correction_revocation_idempotency_and_draft_confirmation(self):
        first = self.review(self.first, "first-day")
        self.assertEqual(self.review(self.first, "first-day"), first)
        with self.assertRaises(ValidationError):
            self.review(self.last, "first-day")
        with self.assertRaises(ValidationError):
            self.review(self.first, "duplicate")
        with self.assertRaises(ValidationError):
            self.review(self.last, "invalid-revocation", decision="REVOKED")
        self.review(self.last, "last-day")
        original = self.draft("with-previous-evidence")
        corrected = self.review(self.first, "correction", previous=first, basis="修订业务日原核对单编号")
        original.refresh_from_db()
        self.assertIsNotNone(original.no_live_invalidated_at)
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(original.pk)
        after_correction = self.draft("with-corrected-evidence")
        revoked = self.review(self.first, "revoke", previous=corrected, decision="REVOKED", basis="重新核对排班执行记录")
        after_correction.refresh_from_db()
        self.assertGreater(after_correction.no_live_invalidated_at, original.no_live_invalidated_at)
        self.assertEqual(self.context()["days_without_records"], 1)
        self.assertIsNone(self.context()["days"][0]["live_duration_seconds"])
        self.assertEqual([row["status_code"] for row in self.history(self.first)], ["REVOKED", "SUPERSEDED", "SUPERSEDED"])
        reopened = self.review(self.first, "new-review", previous=revoked)
        self.assertEqual(reopened["revision_no"], 4)
        self.assertTrue(self.context()["is_ready"])

    def test_explicit_cross_midnight_business_day_and_pending_room_blocking(self):
        live = self.session("known-day-draft", business_date=self.first)
        with self.assertRaises(LiveActivityConflict):
            self.review(self.first, "blocked-first")
        # 跨自然日场次已有明确业务日，仅阻断同业务日。
        last = self.review(self.last, "known-day-last")
        self.assertEqual(last["status_code"], "CONFIRMED")
        self.assertEqual(self.context()["days"][0]["blocking_session_ids"], [live.pk])

    def test_unassigned_cross_midnight_draft_remains_auditable_after_assigning_its_date(self):
        gsv = confirm_monthly_metric(record_monthly_metric(
            project_id=self.project.pk, project_version_id=self.version.pk, period_month=self.month,
            source_system_code="MANUAL", source_record_key="gsv-fact", source_version_key="1", source_line_key="ROOT",
            live_duration_seconds=0, input_manifest={"origin": "MANUAL"}, final_gsv="75.250000",
            gsv_confirmation_note="独立人工核对月度 GSV",
        ).pk)
        first = self.review(self.first, "first-day")
        last = self.review(self.last, "last-day")
        saved = confirm_monthly_metric(self.draft("original-confirmed-month").pk)
        pending = self.session("unknown-day-draft")
        saved.refresh_from_db()
        gsv.refresh_from_db()
        self.assertIsNotNone(saved.no_live_invalidated_at)
        self.assertIsNone(gsv.no_live_invalidated_at)
        self.assertEqual(saved.final_gsv, gsv.final_gsv)
        day_rows = self.context()["days"]
        self.assertEqual([day["blocking_session_ids"] for day in day_rows], [[pending.pk], [pending.pk]])
        self.assertEqual([day["no_live_review"]["status_code"] for day in day_rows], ["STALE", "STALE"])
        for day, previous in ((self.first, first), (self.last, last)):
            with self.assertRaises(LiveActivityConflict):
                self.review(day, "blocked-" + day.isoformat(), previous=previous)
        confirm_live_session(pending.pk, business_date=self.last)
        old = self.history(self.first)[0]
        self.assertEqual((old["status_code"], old["blocking_session_ids"], old["invalidated_by_session_id"]), ("STALE", [], pending.pk))
        factory = RequestFactory()
        query = {"project_id": self.project.pk, "period_month": self.month.isoformat()}
        month = json.loads(monthly_metrics.__wrapped__(factory.get("/preview", query)).content)["items"][0]
        self.assertTrue(month["is_current"])
        self.assertEqual(month["stale_no_live_dates"], [self.first.isoformat(), self.last.isoformat()])
        self.assertEqual((month["live_duration_seconds"], month["total_gmv"], month["total_ad_spend"], month["final_gsv"]),
                         (None, None, None, "75.250000"))
        snapshot = json.loads(rollup_evidence.__wrapped__(factory.get("/preview", {"project_id": self.project.pk}), saved.pk).content)
        self.assertEqual(snapshot["rollup"]["days"][0]["no_live_review"], first)
        self.assertEqual((snapshot["rollup"]["total_gmv"], snapshot["gsv_basis"]["id"]), ("0.000000", gsv.pk))
        # 纯 GSV 月结比较保持采用同一独立确认值，月报依赖失效不会回退版本。
        result = record_month_result(
            project_id=self.project.pk, project_version_id=self.version.pk, period_month=self.month,
            current_month_metric_id=saved.pk,
        )
        self.assertEqual(result.calculation_snapshot["current_metric_gsv"], "75.250000")
        self.review(self.first, "explicit-recheck", previous=first)
        self.assertEqual(self.history(self.first)[1]["invalidated_by_session_id"], pending.pk)

    def test_revocation_marks_only_monthly_versions_that_adopted_the_review(self):
        live = confirm_live_session(self.session("actual", business_date=self.last).pk)
        capture = confirm_metric_capture(record_metric_capture(
            project_id=self.project.pk, session_id=live.pk, scope_code="SESSION", reading_kind_code="INTERVAL",
            source_record_key="full-interval", source_version_key="1", captured_at=live.actual_end_at,
            coverage_start_at=live.actual_start_at, coverage_end_at=live.actual_end_at, gmv="200.00", ad_spend="20.00",
        ).pk)
        confirm_session_metric(record_session_metric(
            session_id=live.pk, interval_start_at=live.actual_start_at, interval_end_at=live.actual_end_at,
            end_capture_id=capture.pk,
        ).pk)
        live_only = confirm_monthly_metric(self.draft("live-only-month").pk)
        proof = self.review(self.first, "first-day")
        with_review = confirm_monthly_metric(self.draft("confirmed-with-review").pk)
        self.review(self.first, "revoke", previous=proof, decision="REVOKED")
        live_only.refresh_from_db()
        with_review.refresh_from_db()
        self.assertIsNone(live_only.no_live_invalidated_at)
        self.assertIsNotNone(with_review.no_live_invalidated_at)
        self.assertEqual(with_review.status_code, "CONFIRMED")
        self.assertEqual(with_review.total_gmv, live_only.total_gmv)
        self.assertEqual(self.context()["current_monthly_metric_id"], with_review.pk)
        updated = confirm_monthly_metric(self.draft("after-revocation").pk)
        self.assertEqual(updated.supersedes_id, with_review.pk)
        self.assertIsNone(updated.no_live_invalidated_at)

    def test_unassigned_midnight_end_and_void_sessions_do_not_block_the_next_day(self):
        pending = self.session("midnight-end", duration=1)
        self.review(self.last, "after-midnight")
        with self.assertRaises(LiveActivityConflict):
            self.review(self.first, "before-midnight")
        pending.status_code = ConfirmationStatus.VOID
        pending.save(update_fields=["status_code"])
        self.review(self.first, "after-void")
        self.assertTrue(self.context()["is_ready"])

    def test_preview_rejects_conflicts_and_preserves_the_requested_scope(self):
        factory = RequestFactory()
        body = {"project_id": self.project.pk, "business_date": self.first.isoformat(), "decision_code": "NO_LIVE",
                "basis": "确认依据", "request_key": "api-day"}
        self.session("preview-conflict", business_date=self.first)
        with self.assertRaises(PreviewRequestError) as conflict:
            business_day_reviews.__wrapped__(factory.post("/preview", body, content_type="application/json"))
        self.assertEqual(conflict.exception.status, 409)
        body["business_date"] = self.last.isoformat()
        response = business_day_reviews.__wrapped__(factory.post("/preview", body, content_type="application/json"))
        self.assertEqual(response.status_code, 201)
        query = {"project_id": self.project.pk, "business_date": self.last.isoformat()}
        history = json.loads(business_day_reviews.__wrapped__(factory.get("/preview", query)).content)
        self.assertEqual(history["items"], [json.loads(response.content)])
        self.assertEqual(BusinessDayReview.objects.count(), 1)
