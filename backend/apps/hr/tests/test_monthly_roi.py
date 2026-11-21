"""验证个人月 ROI 的实播范围、归因版本、缺值与已确认历史。"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from apps.hr.tests import test_performance_inputs as fixture
from apps.hr.services.performance import create_configured_plan_version, create_plan, confirm_member_plan
from apps.hr.services.employment import leave_employment, rehire_employee
from apps.hr.services.performance_inputs import (assert_performance_input_sources_current, confirm_performance_input, get_monthly_roi_coverage, performance_input_sources_need_review)
from apps.hr.services.performance_results import (
    calculate_performance_result, confirm_performance_result, get_performance_component_snapshot,
)
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric,
    record_metric_capture, record_performance_attribution, record_session_metric,
)
from apps.pm.models import LiveRoom, ProjectRoom
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
)


class MonthlyRoiFixtures:
    def coverage(self, **options):
        return get_monthly_roi_coverage(employment_id=self.host.pk, member_plan_id=self.binding.pk, period_month=fixture.MONTH, **options)

    @classmethod
    def setUpTestData(cls):
        # 复用现有主档、一个已确认场次和主播参与关系。每个场次内取两个相邻半小时。
        fixture.PerformanceInputTests.setUpTestData.__func__(cls)
        cls.binding = cls.roi_binding()

    @classmethod
    def roi_binding(cls, *, mixed=False):
        plan = create_plan(plan_code="mixed_roi" if mixed else "probe_roi", name="联调样本个人月 ROI")
        ratio = {"kind": "call", "operator": "DIV", "arguments": [
            {"kind": "input", "code": "personal_gsv"}, {"kind": "input", "code": "personal_ad_spend"},
        ]}
        # 引擎要求方案至少有一项金额。使用显式零元，不假设业务提成比例。
        zero = {"kind": "constant", "unit_code": "CNY", "value_type": "DECIMAL", "value": "0"}
        components = []
        for code, name, unit, contribution, expression in (
            ("monthly_roi", "个人月 ROI", "RATIO", "INFORMATION", ratio),
            ("fixture_pay", "样本金额", "CNY", "ADD", {"kind": "input", "code": "project_gsv"} if mixed else zero),
        ):
            components.append({
                "code": code, "name": name, "unit_code": unit, "contribution": contribution,
                "match_policy": "FIRST_MATCH", "negative_policy": "INCOMPLETE", "no_match_policy": "INCOMPLETE",
                "rules": [{"code": code + "_rule", "expression": expression, "condition": {
                    "kind": "constant", "unit_code": "BOOLEAN", "value_type": "BOOLEAN", "value": True,
                }}],
            })
        version = create_configured_plan_version(
            plan_id=plan.pk, valid_from=fixture.MONTH, parameter_values=[], components=components,
            input_schema=[{"code": code, "value_type": "DECIMAL", "unit_code": "CNY"}
                          for code in (("personal_gsv", "personal_ad_spend", "project_gsv") if mixed else ("personal_gsv", "personal_ad_spend"))],
        )
        inputs = {"personal_gsv": "100", "personal_ad_spend": "50"}
        if mixed:
            inputs["project_gsv"] = "10"
        return confirm_member_plan(
            version_id=version.pk, scope_code="ROOM", scope_id=cls.room.pk, role_code="HOST", valid_from=fixture.MONTH,
            samples=[{"inputs": inputs, "expected": "10" if mixed else "0"}],
            supersedes_id=cls.binding.pk if mixed else None, change_reason="加入同月品牌 GSV" if mixed else None,
        )

    def segment(self, sequence, gsv, spend):
        start = self.start + timedelta(minutes=30 * (sequence - 1))
        end = start + timedelta(minutes=30)
        common = dict(project_id=self.room.project_id, session_id=self.session.pk, captured_at=end,
                      coverage_start_at=start, coverage_end_at=end, source_version_key="v1", reading_kind_code="INTERVAL")
        room_reading = confirm_metric_capture(record_metric_capture(
            **common, scope_code="SESSION", source_record_key=f"room-{sequence}", gmv="20000", ad_spend="8000",
        ).pk)
        metric = confirm_session_metric(record_session_metric(
            session_id=self.session.pk, interval_start_at=start, interval_end_at=end, end_capture_id=room_reading.pk,
        ).pk)
        personal_reading = confirm_metric_capture(record_metric_capture(
            **common, scope_code="PARTICIPANT", live_participant_id=self.participant.pk,
            source_record_key=f"person-{sequence}", gsv=gsv,
        ).pk)
        return confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=metric.pk, attribution_method_code="HOST_SHARE",
            gsv_source_capture_id=personal_reading.pk, attributed_ad_spend=spend, attribution_note="合成投放归因明细",
        ).pk)

    def adopt(self, rows, confirm=True):
        return fixture.PerformanceInputTests._record(self, self.binding, attribution_ids=[row.pk for row in rows], confirm=confirm)

    @staticmethod
    def ratio(item):
        return get_performance_component_snapshot(item.components.get(component__component_code="monthly_roi"))["result_value"]


class MonthlyRoiCoverageTests(MonthlyRoiFixtures, TestCase):
    def test_both_segments_reconcile_to_versions(self):
        rows = [self.segment(1, "6000", "2000"), self.segment(2, "12000", "6000")]
        source = self.adopt(rows)
        self.assertEqual(source.personal_gsv, Decimal("18000"))
        self.assertEqual(source.ad_spend_amount, Decimal("8000"))
        for code in ("personal_gsv", "personal_ad_spend"):
            self.assertEqual(set(source.sources.filter(metric_code=code).values_list("attribution_id", flat=True)),
                             {row.pk for row in rows})
        item = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        self.assertEqual(Decimal(self.ratio(item)), Decimal("2.25"))
        self.assertEqual(Decimal(self.coverage()["roi"]), Decimal("2.25"))

    def test_missing_spend_blocks_confirmation(self):
        source = self.adopt([self.segment(1, "6000", "2000"), self.segment(2, "12000", None)], confirm=False)
        self.assertEqual(source.status_code, "INCOMPLETE")
        self.assertEqual(source.personal_gsv, Decimal("18000"))
        self.assertIsNone(source.ad_spend_amount)
        self.assertEqual(Decimal(self.coverage()["personal_gsv"]), Decimal("18000"))
        self.assertIn("personal_ad_spend", source.incomplete_reason)
        with self.assertRaises(ValidationError):
            confirm_performance_input(source.pk)

    def test_zero_spend_leaves_roi_unresolved(self):
        source = self.adopt([self.segment(1, "6000", "0"), self.segment(2, "12000", "0")])
        item = calculate_performance_result(performance_input_id=source.pk)
        self.assertIsNone(self.ratio(item))
        with self.assertRaises(ValidationError):
            confirm_performance_result(item.pk)
        self.assertEqual(self.coverage()["status"], "ZERO_SPEND")

    def test_omission_is_located_and_partial_period_keeps_explicit_selection(self):
        first = self.segment(1, "6000", "2000")
        second = self.segment(2, "12000", "6000")
        incomplete = self.adopt([first], confirm=False)
        self.assertIsNone(incomplete.personal_gsv)
        with self.assertRaises(ValidationError):
            confirm_performance_input(incomplete.pk)
        detail = self.coverage(attribution_ids=[first.pk])
        self.assertEqual((detail["status"], detail["roi"]), ("INCOMPLETE", None))
        self.assertEqual([(i["code"], i["participant_id"], i["attribution_id"]) for i in detail["issues"]],
                         [("OMITTED_ATTRIBUTION", self.participant.pk, second.pk)])
        partial = fixture.PerformanceInputTests._record(
            self, self.binding, input_key="partial", source_record_key="partial", business_period_start=self.start.date(),
            business_period_end=self.start.date() + timedelta(days=1), attribution_ids=[first.pk], confirm=True,
        )
        self.assertEqual(partial.personal_gsv, Decimal("6000"))
        self.assertFalse(performance_input_sources_need_review(partial.pk))

    def extra_participant(self, room, role, name):
        # 另一业务日的参与段可独立补登；跨房间与角色的范围分别保留。
        day = self.start + timedelta(days=1)
        session = confirm_live_session(record_live_session(
            project_room_id=room.pk, session_key=name, business_date=day.date(),
            actual_start_at=day, actual_end_at=day + timedelta(hours=1),
        ).pk)
        member = self.room_member if (room.pk, role) == (self.room.pk, "HOST") else record_project_member(
            project_id=room.project_id, project_room_id=room.pk, employee_id=self.host.employee_id,
            role_code=role, valid_from=fixture.MONTH,
        )
        return confirm_live_participant(record_live_participant(
            session_id=session.pk, employee_id=self.host.employee_id, member_id=member.pk, role_code=role,
            joined_at=day, left_at=day + timedelta(hours=1), performance_share="1" if role == "HOST" else None,
        ).pk)

    def test_same_employee_other_room_and_role_do_not_expand_this_plan(self):
        self.segment(1, "6000", "2000")
        self.segment(2, "12000", "6000")
        room = ProjectRoom.objects.create(
            project=self.room.project, room=LiveRoom.objects.create(room_code="ROI2", name="第二测试直播间"),
            valid_from=fixture.MONTH, status_code="CONFIRMED", confirmed_at=self.start,
        )
        self.extra_participant(room, "HOST", "second-room")
        self.extra_participant(self.room, "CONTROL", "second-role")
        result = self.coverage()
        self.assertEqual([row["participant_id"] for row in result["participants"]], [self.participant.pk])
        self.assertEqual(Decimal(result["roi"]), Decimal("2.25"))

    def test_new_participation_invalidates_new_adoption_preserving_snapshots(self):
        first, second = self.segment(1, "6000", "2000"), self.segment(2, "12000", "6000")
        source = self.adopt([first, second])
        frozen = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        self.assertFalse(performance_input_sources_need_review(source.pk))
        missing = self.extra_participant(self.room, "HOST", "late-live")
        problem, = self.coverage()["issues"]
        self.assertEqual((problem["code"], problem["participant_id"]), ("MISSING_ATTRIBUTION", missing.pk))
        self.assertTrue(performance_input_sources_need_review(source.pk))
        with self.assertRaisesMessage(ValidationError, "整月实播"):
            assert_performance_input_sources_current(source.pk)
        self.assertEqual(confirm_performance_input(source.pk).pk, source.pk)
        self.assertEqual(Decimal(self.ratio(confirm_performance_result(frozen.pk))), Decimal("2.25"))

    def test_preexisting_draft_with_only_one_confirmed_interval_must_be_revised(self):
        first = self.segment(1, "6000", "2000")
        second = self.segment(2, "12000", "6000")
        # 模拟部署前按旧规则保存、未确认的草稿，之后所有读取与办理使用实际服务。
        with patch("apps.hr.services.performance_inputs._requires_monthly_personal_coverage", return_value=False):
            old = self.adopt([first], confirm=False)
        self.assertTrue(performance_input_sources_need_review(old.pk))
        with self.assertRaisesMessage(ValidationError, "整月实播"):
            confirm_performance_input(old.pk)
        self.assertEqual(old.personal_gsv, Decimal("6000"))
        self.assertIn(second.pk, self.coverage()["expected_attribution_ids"])

    def test_rehire_in_same_month_separates_business_day_ownership(self):
        self.segment(1, "6000", "2000")
        self.segment(2, "12000", "6000")
        leave_employment(employment_id=self.host.pk, left_on=self.start.date())
        new = rehire_employee(employee_id=self.host.employee_id, employee_no="HR03", hired_on=self.start.date() + timedelta(days=1),
                              assignment=self.assignment)
        new_part = self.extra_participant(self.room, "HOST", "rehired")
        old = self.coverage()
        self.assertEqual([(p["participant_id"]) for p in old["participants"]], [self.participant.pk])
        self.assertEqual(Decimal(old["roi"]), Decimal("2.25"))
        current = get_monthly_roi_coverage(employment_id=new.pk, member_plan_id=self.binding.pk, period_month=fixture.MONTH)
        self.assertEqual([p["participant_id"] for p in current["participants"]], [new_part.pk])
        self.assertEqual(current["status"], "INCOMPLETE")

    def test_pending_draft_and_confirmed_capture_correction(self):
        from apps.pm.services.metrics import revise_metric_capture
        first, second = self.segment(1, "6000", "2000"), self.segment(2, "12000", "6000")
        source = self.adopt([first, second], confirm=False)
        old = second.gsv_source_capture
        revised = revise_metric_capture(
            project_id=self.room.project_id, capture_id=old.pk, source_version_key="v2", correction_reason="复核读数",
            captured_at=old.captured_at, reading_kind_code=old.reading_kind_code, coverage_start_at=old.coverage_start_at,
            coverage_end_at=old.coverage_end_at, gsv="13000",
        )
        self.assertEqual(self.coverage()["status"], "COMPLETE")
        confirm_metric_capture(revised.pk)
        self.assertIn(("STALE_SOURCE", second.pk), [(i["code"], i["attribution_id"]) for i in self.coverage()["issues"]])
        with self.assertRaises(ValidationError):
            confirm_performance_input(source.pk)

    def test_only_half_a_participant_has_attribution(self):
        row = self.segment(1, "0", "20")
        partial = self.coverage()
        self.assertIsNone(partial["roi"])
        self.assertEqual(partial["issues"][0]["code"], "UNCOVERED_END")
        second = self.segment(2, "0", "20")
        self.assertEqual(self.adopt([row, second]).personal_gsv, Decimal(0))
        self.assertEqual(Decimal(self.coverage()["roi"]), Decimal(0))
