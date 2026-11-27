"""验证按业务日的经营汇总、GSV 原依据和草稿确认重验。"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, LiveSession, MonthlyMetric, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import _digest, confirm_metric_capture, confirm_session_metric, record_metric_capture, record_session_metric, revise_metric_capture
from apps.pm.services.operating_rollups import (
    LEGACY_ROLLUP_METHOD, SOURCE_SYSTEM, get_monthly_operating_rollup, invalidate_rollups_for_live_session,
    record_operating_rollup, stale_rollup_session_ids,
)
from apps.pm.services.operations import _project_lock, confirm_live_session, confirm_monthly_metric, record_live_session, record_monthly_metric
from apps.pm.tests.monthly_metrics_preview_urls import confirm, operating_rollup, rollup_evidence


@override_settings(TIME_ZONE="Asia/Shanghai")
class OperatingRollupTests(TestCase):
    """采用两间房并行跨月实播作为可复核的业务夹具。"""

    @classmethod
    def setUpTestData(cls):
        cls.month, cls.day = date(2026, 11, 1), date(2026, 11, 30)
        cls.start = datetime(2026, 11, 30, 22, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.end = cls.start + timedelta(hours=5)
        dept = Department.objects.create(code="rollup", name="运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="rollup-client", create_request_fingerprint="a" * 64, name="汇总客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="rollup-project", create_request_fingerprint="b" * 64,
            name="汇总品牌", department=dept, starts_on=cls.month,
        )
        cls.version = ProjectVersion.objects.create(
            project=cls.project, revision_no=1, department=dept, department_name_snapshot=dept.name,
            effective_from_at=datetime(2026, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai")),
            project_name_snapshot=cls.project.name, project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        cls.room1, cls.room2 = [
            ProjectRoom.objects.create(
                project=cls.project, room=LiveRoom.objects.create(room_code=str(number), name=f"测试直播间{number}"),
                valid_from=cls.month, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
            ) for number in (1, 2)
        ]

    def session(self, room):
        return confirm_live_session(record_live_session(
            project_room_id=room.pk, session_key=f"rollup-session-{room.pk}", business_date=self.day,
            actual_start_at=self.start, actual_end_at=self.end,
        ).pk)

    def capture(self, key, session, gmv, spend, *, start=None, end=None):
        end = end or self.end
        return confirm_metric_capture(record_metric_capture(
            project_id=self.project.pk, scope_code="SESSION", session_id=session.pk, reading_kind_code="INTERVAL",
            source_record_key=key, source_version_key="1", captured_at=end,
            coverage_start_at=start or self.start, coverage_end_at=end, gmv=gmv, ad_spend=spend, gsv="7000",
        ).pk)

    def interval(self, session, source):
        return confirm_session_metric(record_session_metric(
            session_id=session.pk, interval_start_at=source.coverage_start_at,
            interval_end_at=source.coverage_end_at, end_capture_id=source.pk,
        ).pk)

    def manual_metric(self, key="manual-month", *, month=None, amount="7345.123456", note="人工确认月度品牌 GSV"):
        return confirm_monthly_metric(record_monthly_metric(
            project_id=self.project.pk, project_version_id=self.version.pk, period_month=month or self.month,
            source_system_code="MANUAL", source_record_key=key, source_version_key="1", source_line_key="ROOT",
            live_duration_seconds=18000, input_manifest={"origin": "MANUAL"}, final_gsv=amount,
            gsv_confirmation_note=note,
        ).pk)

    def context(self, month=None):
        return get_monthly_operating_rollup(project_id=self.project.pk, period_month=month or self.month)

    def payload(self, context, key="rollup-request"):
        return {
            "project_id": self.project.pk, "project_version_id": self.version.pk, "period_month": self.month,
            "rollup_token": context["rollup_token"], "source_record_key": key, "review_reference": "核对两间实播及区间清单",
        }

    def test_cross_midnight_parallel_rooms_preserve_explicit_monthly_gsv(self):
        manual = self.manual_metric()
        left, right = self.session(self.room1), self.session(self.room2)
        first = self.interval(left, self.capture("room-1", left, "8000", "900"))
        second = self.interval(right, self.capture("room-2", right, "120", "20"))
        # 额外的原始读数属于证据，区间未采用时不参与汇总。
        self.capture("unused-source", left, "999", "888")
        context = self.context()
        self.assertTrue(context["is_ready"])
        self.assertEqual(context["days_without_records"], 29)
        self.assertEqual([row["business_date"] for row in context["days"]], ["2026-11-30"])
        self.assertEqual((context["live_duration_seconds"], context["total_gmv"], context["total_ad_spend"]), (36000, "8120.000000", "920.000000"))
        self.assertEqual(self.context(date(2026, 12, 1))["issues"], ["NO_CONFIRMED_SESSIONS"])
        self.assertEqual(context["gsv_options"][0]["id"], manual.pk)
        self.assertEqual(MonthlyMetric.objects.count(), 1)

        data = self.payload(context)
        draft = record_operating_rollup(**data)
        self.assertEqual(record_operating_rollup(**data).pk, draft.pk)
        self.assertEqual((draft.status_code, draft.final_gsv, draft.gsv_confirmation_note), ("DRAFT", manual.final_gsv, manual.gsv_confirmation_note))
        self.assertEqual(draft.input_manifest["gsv_basis"]["id"], manual.pk)
        self.assertEqual(draft.implied_refund_rate, Decimal("0.09542815"))
        # 新草稿的依据固定了退款率公式，中途清空比例须重新核实。
        MonthlyMetric.objects.filter(pk=draft.pk).update(implied_refund_rate=None)
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(draft.pk)
        MonthlyMetric.objects.filter(pk=draft.pk).update(implied_refund_rate=draft.implied_refund_rate)
        ids = {entry["id"] for day in draft.input_manifest["rollup"]["days"] for item in day["sessions"] for entry in item["intervals"]}
        self.assertEqual(ids, {first.pk, second.pk})
        reviewed = confirm_monthly_metric(draft.pk)
        self.assertEqual((reviewed.revision_no, reviewed.final_gsv, reviewed.status_code), (2, Decimal("7345.123456"), "CONFIRMED"))
        manual.refresh_from_db()
        self.assertEqual((manual.revision_no, manual.final_gsv, manual.total_gmv), (1, Decimal("7345.123456"), None))

    def test_operating_refresh_only_adopts_latest_brand_correction_across_repeated_rollups(self):
        """连续刷新实播时每版均指回同一张品牌原单，更新品牌后旧 GSV 不可重新选用。"""
        from apps.core.models import User
        from apps.pm.services.brand_statements import register_statement
        from unittest.mock import patch

        session = self.session(self.room1)
        self.interval(session, self.capture("brand-gmv", session, "100000", "200"))
        actor = User.objects.create_user("brand_source_operator")
        def statement(current, previous, amount, key):
            data = {"statement_amount": amount, "statement_reference": key,
                    "statement_received": "2026-12-03", "statement_baseline": current.pk if current else 0}
            # 正式接口用真实任用单独覆盖经理权限；此处固定收单日，只验证跨来源版本链。
            with patch("apps.pm.services.brand_statements.actor_memberships", return_value={"MANAGER": True}), \
                 patch("apps.pm.services.brand_statements.timezone.localdate", return_value=date(2026, 12, 3)):
                return register_statement(self.project, self.month, self.version, current, previous, data, actor.pk, key)

        first = statement(None, None, "80000", "first-statement")
        rollup = confirm_monthly_metric(record_operating_rollup(**self.payload(self.context(), "first-summary")).pk)
        self.assertEqual((rollup.implied_refund_rate, rollup.input_manifest["gsv_basis"]["id"]), (Decimal("0.2"), first.pk))
        again = confirm_monthly_metric(record_operating_rollup(**self.payload(self.context(), "second-summary")).pk)
        self.assertEqual(again.input_manifest["gsv_basis"]["id"], first.pk)
        changed = statement(again, first, "75000", "brand-correction")
        self.assertEqual((changed.total_gmv, changed.implied_refund_rate), (Decimal("100000"), Decimal("0.25")))
        self.assertEqual(changed.input_manifest["rollup"], again.input_manifest["rollup"])
        context = self.context()
        self.assertEqual([row["id"] for row in context["gsv_options"]], [changed.pk])
        with self.assertRaises(ValidationError):
            record_operating_rollup(**self.payload(context, "out-of-date"), gsv_source_id=first.pk)
        adopted = confirm_monthly_metric(record_operating_rollup(**self.payload(context, "new-summary")).pk)
        self.assertEqual(adopted.input_manifest["gsv_basis"]["id"], changed.pk)
        self.assertEqual(adopted.implied_refund_rate, Decimal("0.25"))

    def test_missing_coverage_or_amount_cannot_be_saved_as_zero(self):
        session = self.session(self.room1)
        self.interval(session, self.capture("partial", session, "30", "0", end=self.start + timedelta(hours=1)))
        context = self.context()
        self.assertFalse(context["is_ready"])
        self.assertIn("INCOMPLETE_INTERVAL_COVERAGE", context["issues"])
        self.assertIsNone(context["total_gmv"])
        with self.assertRaises(ValidationError):
            record_operating_rollup(**self.payload(context))
        self.interval(session, self.capture("complete-time", session, "70", None, start=self.start + timedelta(hours=1)))
        context = self.context()
        self.assertEqual(context["total_gmv"], "100.000000")
        self.assertIsNone(context["total_ad_spend"])
        self.assertIn("AD_SPEND_MISSING_OR_INVALID", context["issues"])

    def test_shifted_business_day_rechecks_only_frozen_months_that_adopted_original_session(self):
        manual = self.manual_metric()
        original = self.session(self.room1)
        self.interval(original, self.capture("old-day-rollup", original, "80", "0"))
        before = self.context()
        frozen = confirm_monthly_metric(record_operating_rollup(**self.payload(before)).pk)
        draft = record_operating_rollup(**self.payload(self.context(), "pending-month-recheck"))
        replacement = LiveSession.objects.create(
            project_room=self.room1, project_version=self.version, session_key=original.session_key,
            revision_no=2, supersedes=original, correction_reason="实播实际归入次月业务日",
            business_date=date(2026, 12, 1), actual_start_at=self.start, actual_end_at=self.end, duration_seconds=18000,
        )
        self.assertFalse(self.context()["current_rollup_requires_live_review"])
        self.assertEqual(self.context()["total_gmv"], "80.000000")
        self.assertEqual(self.context()["issues"], [])

        LiveSession.objects.filter(pk=replacement.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        next_context = self.context()
        self.assertTrue(next_context["current_rollup_requires_live_review"])
        self.assertEqual(next_context["stale_live_session_ids"], [original.pk])
        self.assertEqual(next_context["issues"], ["NO_CONFIRMED_SESSIONS"])
        december = self.context(date(2026, 12, 1))
        self.assertEqual(december["days"][0]["sessions"][0]["session_id"], replacement.pk)
        self.assertIsNone(december["total_gmv"])
        self.assertEqual(stale_rollup_session_ids([manual, frozen]), {frozen.pk: [original.pk]})
        with self.assertRaisesMessage(ValidationError, "采用的实播场次已有确认更正"):
            confirm_monthly_metric(draft.pk)
        unrelated = MonthlyMetric.objects.create(
            project=self.project, project_version=self.version, period_month=self.month, revision_no=10,
            source_system_code=SOURCE_SYSTEM, source_record_key="different-frozen-session", source_version_key="1",
            source_line_key="ROOT", live_duration_seconds=0,
            input_manifest={"rollup": {"days": [{"sessions": [{"session_id": replacement.pk}]}]}},
        )
        with transaction.atomic():
            _project_lock(self.project.pk)
            invalidate_rollups_for_live_session(original)
        frozen.refresh_from_db()
        draft.refresh_from_db()
        manual.refresh_from_db()
        unrelated.refresh_from_db()
        invalidated_at = frozen.live_fact_invalidated_at
        self.assertIsNotNone(invalidated_at)
        self.assertEqual(draft.live_fact_invalidated_at, invalidated_at)
        self.assertIsNone(manual.live_fact_invalidated_at)
        self.assertIsNone(unrelated.live_fact_invalidated_at)
        with transaction.atomic():
            _project_lock(self.project.pk)
            invalidate_rollups_for_live_session(original)
        frozen.refresh_from_db()
        self.assertEqual(frozen.live_fact_invalidated_at, invalidated_at)
        self.assertEqual(frozen.total_gmv, Decimal(80))
        self.assertEqual(frozen.final_gsv, manual.final_gsv)
        self.assertEqual(frozen.input_manifest["rollup"]["days"][0]["sessions"][0]["session_id"], original.pk)
        self.assertIsNone(frozen.no_live_invalidated_at)

    def test_confirm_rechecks_confirmed_interval_sources_even_without_gsv(self):
        session = self.session(self.room1)
        original = self.capture("corrected-source", session, "80", "0")
        interval = self.interval(session, original)
        context = self.context()
        self.assertEqual(context["total_ad_spend"], "0.000000")
        draft = record_operating_rollup(**self.payload(context))
        change = revise_metric_capture(
            project_id=self.project.pk, capture_id=original.pk, source_version_key="2", correction_reason="复核",
            captured_at=self.end, reading_kind_code="INTERVAL", coverage_start_at=self.start, coverage_end_at=self.end,
            gmv="80", ad_spend="0",
        )
        self.assertEqual(self.context()["rollup_token"], context["rollup_token"])
        confirm_metric_capture(change.pk)
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(draft.pk)
        self.assertEqual(record_operating_rollup(**self.payload(context)).pk, draft.pk)
        corrected = confirm_session_metric(record_session_metric(
            session_id=session.pk, interval_start_at=self.start, interval_end_at=self.end, end_capture_id=change.pk,
            supersedes_id=interval.pk, correction_reason="采用新确认来源",
        ).pk)
        next_context = self.context()
        self.assertNotEqual(next_context["rollup_token"], context["rollup_token"])
        next_draft = record_operating_rollup(**self.payload(next_context, "rollup-next"))
        self.assertEqual(confirm_monthly_metric(next_draft.pk).total_gmv, Decimal("80"))
        self.assertEqual(next_draft.input_manifest["rollup"]["days"][0]["sessions"][0]["intervals"][0]["id"], corrected.pk)

    def test_gsv_revision_and_missing_note_protect_current_authoritative_value(self):
        session = self.session(self.room1)
        self.interval(session, self.capture("full", session, "80", "0"))
        self.manual_metric()
        initial = self.context()
        draft = record_operating_rollup(**self.payload(initial))
        # 即使数值相同，新确认版本仍使旧草稿需要重新选择和核对。
        current = self.manual_metric("corrected-month")
        with self.assertRaises(ValidationError):
            confirm_monthly_metric(draft.pk)
        self.assertEqual(self.context()["current_monthly_metric_id"], current.pk)
        self.manual_metric("old-import-no-note", note=None)
        context = self.context()
        self.assertTrue(context["current_gsv_requires_review"])
        with self.assertRaises(ValidationError):
            record_operating_rollup(**self.payload(context, "invalid-gsv"))
        saved = record_operating_rollup(**self.payload(context, "chosen-gsv"), gsv_source_id=current.pk)
        self.assertEqual(saved.input_manifest["gsv_basis"]["id"], current.pk)
        self.assertEqual(confirm_monthly_metric(saved.pk).final_gsv, Decimal("7345.123456"))

    def test_unassigned_business_day_is_pending(self):
        session = self.session(self.room1)
        self.interval(session, self.capture("fully-covered", session, "80", "0"))
        unresolved = record_live_session(
            project_room_id=self.room2.pk, session_key="unknown-business-day",
            actual_start_at=self.start, actual_end_at=self.end,
        )
        context = self.context()
        self.assertEqual(context["unassigned_business_day_session_ids"], [unresolved.pk])
        self.assertIn("UNASSIGNED_BUSINESS_DAY", context["issues"])
        self.assertIsNone(context["live_duration_seconds"])

    def test_previous_rollup_draft_keeps_its_original_confirmation_contract(self):
        session = self.session(self.room1)
        self.interval(session, self.capture("previous-method", session, "80", "0"))
        current = self.context()
        old_rollup = {key: current[key] for key in (
            "window", "days_without_records", "unassigned_business_day_session_ids", "is_ready",
            "live_duration_seconds", "total_gmv", "total_ad_spend", "issues",
        )}
        old_rollup["days"] = [{key: current["days"][0][key] for key in (
            "business_date", "live_duration_seconds", "total_gmv", "total_ad_spend", "confirmed_session_count",
            "pending_session_ids", "overlapping_room_ids", "sessions", "issues",
        )}]
        previous = record_monthly_metric(
            project_id=self.project.pk, project_version_id=self.version.pk, period_month=self.month,
            source_system_code=SOURCE_SYSTEM, source_record_key="previous-draft", source_version_key="1", source_line_key="ROOT",
            live_duration_seconds=old_rollup["live_duration_seconds"], total_gmv=old_rollup["total_gmv"],
            total_ad_spend=old_rollup["total_ad_spend"], source_reference="旧版核对依据",
            input_manifest={"origin": SOURCE_SYSTEM, "method": LEGACY_ROLLUP_METHOD, "gsv_basis": None,
                            "current_monthly_metric_id": None, "rollup": old_rollup, "request": {
                                "project_version_id": self.version.pk, "review_reference": "旧版核对依据",
                                "gsv_source_id": None, "rollup_token": _digest([LEGACY_ROLLUP_METHOD, old_rollup, None]),
                            }},
        )
        confirmed = confirm_monthly_metric(previous.pk)
        self.assertEqual(confirmed.status_code, ConfirmationStatus.CONFIRMED)
        self.assertEqual(confirmed.input_manifest["rollup"], old_rollup)

    def test_preview_routes_share_monthly_confirmation_and_frozen_evidence(self):
        session = self.session(self.room1)
        self.interval(session, self.capture("fully-covered", session, "80", "0"))
        self.manual_metric()
        factory = RequestFactory()
        data = {"project_id": self.project.pk, "period_month": self.month.isoformat()}
        preview = json.loads(operating_rollup.__wrapped__(factory.get("/preview", data)).content)
        draft = json.loads(operating_rollup.__wrapped__(factory.post(
            "/preview", {**self.payload(preview), **data}, content_type="application/json",
        )).content)
        self.assertTrue(draft["is_rollup"])
        reviewed = json.loads(confirm.__wrapped__(factory.post("/preview", {}, content_type="application/json"), draft["id"]).content)
        self.assertTrue(reviewed["is_current"])
        evidence = json.loads(rollup_evidence.__wrapped__(factory.get("/preview", {"project_id": self.project.pk}), draft["id"]).content)
        self.assertEqual(evidence["gsv_basis"]["final_gsv"], "7345.123456")
