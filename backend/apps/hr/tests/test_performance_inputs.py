"""验证输入采用版本、任用与业务范围，及个人 GSV 的来源边界。"""

from base64 import b64encode
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, MemberPlan, RecordStatus
from apps.hr.performance_input_models import PerformanceInputSource
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.performance import TIER_ENGINE_VERSION, confirm_member_plan, create_plan, create_plan_version
from apps.hr.services.performance_inputs import (
    ManagedProjectSource, assert_performance_input_sources_current, confirm_performance_input, list_performance_inputs,
    record_performance_input,
)
from apps.hr.services.performance_results import (
    calculate_performance_result, confirm_performance_result, get_performance_component_snapshot, get_performance_item_amounts,
)
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, MonthlyMetric, MonthlyTarget, Project, ProjectRoom, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric, record_metric_capture,
    record_performance_attribution, record_session_metric, revise_metric_capture,
)
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, confirm_monthly_metric, record_live_participant, record_live_session,
    record_monthly_metric, record_project_member,
)
from apps.pm.services.project_lifecycle import confirm_monthly_target, record_monthly_target


MONTH = date(2026, 11, 1)
NEXT_MONTH = date(2026, 12, 1)
CONFIRMED = RecordStatus.CONFIRMED


class PerformanceInputTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="ops", name="运营")
        assignment = AssignmentDetails(department.pk, "直播运营", Assignment.EmploymentType.REGULAR)
        cls.assignment = assignment
        cls.host = hire_employee(full_name="测试主播", employee_no="HR01", hired_on=MONTH, assignment=assignment)
        cls.manager = hire_employee(full_name="测试经理", employee_no="HR02", hired_on=MONTH, assignment=assignment)
        client = Client.objects.create(
            client_code="C2026110001", code_month=MONTH, sequence_no=1, name="测试客户",
            create_request_key="input-client", create_request_fingerprint="a" * 64,
        )
        cls.projects, cls.metrics, cls.managed_members = [], [], []
        cls.start = datetime(2026, 11, 3, 9, tzinfo=timezone.get_default_timezone())
        cls.end = cls.start + timedelta(hours=1)
        for index, gsv in enumerate(("100.012345", "200.123456"), start=1):
            project = Project.objects.create(
                client=client, department=department, starts_on=MONTH,
                project_code=f"P202611{index:04d}", code_month=MONTH, sequence_no=index,
                name=f"测试品牌 {index}", create_request_key=f"input-project-{index}", create_request_fingerprint="b" * 64,
            )
            version = ProjectVersion.objects.create(
                project=project, revision_no=1, effective_from_at=cls.start - timedelta(days=2), department=department,
                department_name_snapshot=department.name, project_name_snapshot=project.name,
                project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
            )
            cls.projects.append(project)
            cls.metrics.append(MonthlyMetric.objects.create(
                project=project, project_version=version, period_month=MONTH, final_gsv=gsv,
                source_system_code="PM", source_record_key=f"month-{index}", source_version_key="v1", source_line_key="ROOT",
                live_duration_seconds=3600, input_manifest_digest="c" * 64, input_manifest={},
                status_code=CONFIRMED, confirmed_at=timezone.now(),
            ))
            cls.managed_members.append(record_project_member(
                project_id=project.pk, employee_id=cls.manager.employee_id, role_code="MANAGER", valid_from=MONTH,
            ))
        room = LiveRoom.objects.create(room_code="10", name="测试直播间")
        cls.room = ProjectRoom.objects.create(
            project=cls.projects[0], room=room, valid_from=MONTH, status_code=CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.room_member = record_project_member(
            project_id=cls.projects[0].pk, project_room_id=cls.room.pk, employee_id=cls.host.employee_id,
            role_code="HOST", valid_from=MONTH,
        )
        cls.session = confirm_live_session(record_live_session(
            project_room_id=cls.room.pk, session_key="input-live", business_date=cls.start.date(),
            actual_start_at=cls.start, actual_end_at=cls.end,
        ).pk)
        cls.participant = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=cls.host.employee_id, member_id=cls.room_member.pk,
            role_code="HOST", joined_at=cls.start, left_at=cls.end, performance_share="0.6",
        ).pk)

    def _binding(self, code, *, scope=MemberPlan.Scope.ROOM, scope_id=None, role="HOST"):
        plan = create_plan(plan_code=f"test_{code}", name="测试绩效")
        version = create_plan_version(
            plan_id=plan.pk, valid_from=MONTH,
            input_schema=[{"code": code, "unit_code": "CNY", "value_type": "DECIMAL"}], parameter_values=[],
            expression={"kind": "input", "code": code},
        )
        return confirm_member_plan(
            version_id=version.pk, scope_code=scope, scope_id=scope_id or self.room.pk, role_code=role,
            valid_from=MONTH, samples=[{"inputs": {code: "10"}, "expected": "10"}],
        )

    def _attribution(self, *, reported_roi=None, roi_source_reference=None, confirm_revised=True, attributed_ad_spend=None):
        capture_args = {
            "project_id": self.projects[0].pk, "session_id": self.session.pk, "reading_kind_code": "INTERVAL",
            "coverage_start_at": self.start, "coverage_end_at": self.end,
            "captured_at": self.end + timedelta(minutes=5), "source_version_key": "v1",
        }
        captured = confirm_metric_capture(record_metric_capture(
            **capture_args, scope_code="SESSION", source_record_key="input-room-metric", gmv="100", gsv="90", ad_spend="40",
        ).pk)
        metric = confirm_session_metric(record_session_metric(
            session_id=self.session.pk, interval_start_at=self.start, interval_end_at=self.end, end_capture_id=captured.pk,
            reported_roi=reported_roi, roi_source_reference=roi_source_reference,
        ).pk)
        fields = {
            "live_participant_id": self.participant.pk, "session_metric_id": metric.pk, "attribution_method_code": "HOST_SHARE",
        }
        initial = confirm_performance_attribution(record_performance_attribution(**fields).pk)
        personal_capture = confirm_metric_capture(record_metric_capture(
            **capture_args, scope_code="PARTICIPANT", live_participant_id=self.participant.pk,
            source_record_key="input-personal-gsv", gsv="42.123456",
        ).pk)
        revised = record_performance_attribution(
            **fields, gsv_source_capture_id=personal_capture.pk, supersedes_id=initial.pk, correction_reason="个人 GSV 已核对",
            attributed_ad_spend=attributed_ad_spend, attribution_note="个人消耗已核对" if attributed_ad_spend is not None else None,
        )
        if confirm_revised:
            revised = confirm_performance_attribution(revised.pk)
        return initial, revised

    def _revise_capture(self, capture, **amounts):
        return revise_metric_capture(
            project_id=self.projects[0].pk, capture_id=capture.pk, source_version_key="v2", correction_reason="项目核对",
            captured_at=capture.captured_at, reading_kind_code=capture.reading_kind_code,
            coverage_start_at=capture.coverage_start_at, coverage_end_at=capture.coverage_end_at, **amounts,
        )

    def _record(self, binding, **overrides):
        values = {
            "input_key": "test-input", "employee_id": self.host.employee_id, "employment_id": self.host.pk,
            "member_id": self.room_member.pk, "member_plan_id": binding.pk, "plan_version_id": binding.plan_version_id,
            "period_month": MONTH, "business_period_start": MONTH, "business_period_end": NEXT_MONTH,
            "source_system_code": "PM", "source_record_key": "test-input-source", "source_version_key": "v1",
        }
        return record_performance_input(**(values | overrides))

    def _month_metric_revision(self, original, value):
        return record_monthly_metric(
            project_id=original.project_id, project_version_id=original.project_version_id, period_month=original.period_month,
            source_system_code=original.source_system_code, source_record_key=original.source_record_key,
            source_version_key="v2", source_line_key=original.source_line_key, live_duration_seconds=original.live_duration_seconds,
            input_manifest=original.input_manifest, final_gsv=value, gsv_confirmation_note="已核对月实绩来源",
        )

    def test_reported_interval_roi_requires_explicit_evidence_and_preserves_old_version(self):
        previous, _ = self._attribution()
        old_metric = previous.session_metric
        values = {"session_id": self.session.pk, "interval_start_at": self.start, "interval_end_at": self.end,
                  "end_capture_id": old_metric.end_capture_id, "supersedes_id": old_metric.pk, "correction_reason": "补录区间来源"}
        with self.assertRaisesMessage(ValidationError, "区间 ROI 和同区间来源说明须一并提供"):
            record_session_metric(**values, reported_roi="2.5")
        revision = record_session_metric(**values, reported_roi="2.5", roi_source_reference="运营核对单 A-01")
        self.assertEqual(record_session_metric(**values, reported_roi="2.500000", roi_source_reference="运营核对单 A-01").pk, revision.pk)
        result = confirm_session_metric(revision.pk)
        self.assertEqual(result.calculation_snapshot["roi_source"], {"value": "2.500000", "reference": "运营核对单 A-01"})
        old_metric.refresh_from_db()
        self.assertIsNone(old_metric.roi)

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()})
    def test_roi_tier_uses_confirmed_interval_and_personal_gsv_as_distinct_facts(self):
        plan = create_plan(plan_code="roi_commission", name="区间 ROI 选档")
        version = create_plan_version(
            plan_id=plan.pk, valid_from=MONTH, engine_version=TIER_ENGINE_VERSION,
            input_schema=[{"code": "personal_gsv", "unit_code": "CNY", "value_type": "DECIMAL"},
                          {"code": "session_interval_roi", "unit_code": "RATIO", "value_type": "DECIMAL"}],
            parameter_values=[{"code": "rate", "unit_code": "RATIO", "value_type": "DECIMAL", "value": "0.10"}],
            expression={"kind": "tier", "mode": "WHOLE", "selector": {"kind": "input", "code": "session_interval_roi"},
                        "base": {"kind": "input", "code": "personal_gsv"}, "bands": [
                            {"lower": "2.50", "upper": None, "lower_inclusive": True, "upper_inclusive": False, "rate": "rate"},
                        ]},
        )
        binding = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk, role_code="HOST", valid_from=MONTH,
            samples=[{"inputs": {"personal_gsv": "42.123456", "session_interval_roi": "2.50"}, "expected": "4.21"}],
        )
        pending = self._record(binding)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIn("session_interval_roi", pending.incomplete_reason)
        _, attribution = self._attribution(reported_roi="2.50", roi_source_reference="该经营区间确认读数")
        source = self._record(
            binding, attribution_ids=[attribution.pk], source_version_key="v2", supersedes_id=pending.pk,
            correction_reason="补齐已确认实播区间及个人 GSV", confirm=True,
        )
        self.assertEqual(source.sources.get(metric_code="session_interval_roi").adopted_value, Decimal("2.5"))
        self.assertEqual(source.personal_gsv, Decimal("42.123456"))
        item = calculate_performance_result(performance_input_id=source.pk)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("4.21"))

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_personal_gsv_requires_confirmed_attribution_and_preserves_history(self):
        binding = self._binding("personal_gsv")
        initial, revised = self._attribution(confirm_revised=False)
        first = self._record(binding, attribution_ids=[initial.pk], monthly_metric_id=self.metrics[0].pk)
        self.assertIsNone(first.personal_gsv)
        self.assertIsNone(first.monthly_metric_id)
        self.assertEqual(first.status_code, RecordStatus.INCOMPLETE)
        self.assertIn("personal_gsv", first.incomplete_reason)
        self.assertEqual(first.request_snapshot["attribution_ids"], [initial.pk])
        self.assertEqual(first.request_snapshot["monthly_metric_id"], self.metrics[0].pk)
        with self.assertRaises(ValidationError):
            confirm_performance_input(first.pk)
        revised = confirm_performance_attribution(revised.pk)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            pending = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"][0]
        self.assertEqual(pending["stale_attribution_ids"], [initial.pk])
        self.assertEqual(pending["sources"], [])
        with self.assertRaisesMessage(ValidationError, "此来源版本已登记不同内容"):
            self._record(binding, attribution_ids=[revised.pk])
        with self.assertRaisesMessage(ValidationError, "当前确认归因"):
            self._record(binding, input_key="duplicate", source_record_key="duplicate", attribution_ids=[initial.pk, revised.pk])

        correction = {
            "attribution_ids": [revised.pk], "supersedes_id": first.pk, "correction_reason": "已获得个人来源",
            "source_version_key": "v2", "confirm": True,
        }
        result = self._record(binding, **correction)
        self.assertEqual(self._record(binding, **correction).pk, result.pk)
        self.assertEqual(result.status_code, CONFIRMED)
        self.assertEqual(result.personal_gsv, Decimal("42.123456"))
        self.assertEqual(result.sources.get().attribution_id, revised.pk)
        self.assertEqual(result.sources.get().adopted_value, Decimal("42.123456"))
        first.refresh_from_db()
        self.assertIsNone(first.personal_gsv)
        self.assertEqual(first.status_code, RecordStatus.INCOMPLETE)

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_replaced_room_reading_requires_new_interval_and_attribution_but_preserves_confirmed_history(self):
        binding = self._binding("personal_gmv")
        _, old = self._attribution()
        source = self._record(binding, attribution_ids=[old.pk], confirm=True)
        item = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        pending = self._record(
            binding, input_key="another-period", source_record_key="another-period", attribution_ids=[old.pk],
            business_period_start=MONTH + timedelta(days=1),
        )
        new_capture = self._revise_capture(old.session_metric.end_capture, gmv="120", gsv="90", ad_spend="40")
        # A PM draft must leave the confirmed source selectable.
        options_url = "/api/preview/performance-input-options/"
        filters = {"employee_id": self.host.employee_id, "member_plan_id": binding.pk, "member_id": self.room_member.pk,
                   "business_period_start": MONTH, "business_period_end": NEXT_MONTH}
        database_name = "mboss_model_test_0123456789ab"
        with patch.dict(settings.DATABASES["default"], NAME=database_name):
            self.assertEqual([row["id"] for row in self.client.get(options_url, filters).json()["attributions"]], [old.pk])
        confirm_metric_capture(new_capture.pk)

        with patch.dict(settings.DATABASES["default"], NAME=database_name):
            self.assertEqual(self.client.get(options_url, filters).json()["attributions"], [])
            rows = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"]
        history = next(row for row in rows if row["id"] == source.pk)
        self.assertEqual(history["stale_attribution_ids"], [old.pk])
        self.assertEqual(history["sources"][0]["source_id"], old.pk)
        self.assertEqual(history["personal_gmv"], "60.000000")
        with self.assertRaisesMessage(ValidationError, "当前确认归因"):
            self._record(binding, input_key="new-input", source_record_key="new-input", attribution_ids=[old.pk])
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            confirm_performance_input(pending.pk)
        self.assertEqual(confirm_performance_input(source.pk).pk, source.pk)
        self.assertEqual(confirm_performance_result(item.pk).pk, item.pk)
        self.assertEqual(calculate_performance_result(performance_input_id=source.pk).pk, item.pk)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("60"))

        interval = confirm_session_metric(record_session_metric(
            session_id=self.session.pk, interval_start_at=self.start, interval_end_at=self.end,
            end_capture_id=new_capture.pk, supersedes_id=old.session_metric_id, correction_reason="换用更正读数",
        ).pk)
        new = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=interval.pk, attribution_method_code="HOST_SHARE",
            gsv_source_capture_id=old.gsv_source_capture_id, supersedes_id=old.pk, correction_reason="换用更正区间",
        ).pk)
        with patch.dict(settings.DATABASES["default"], NAME=database_name):
            self.assertEqual([row["id"] for row in self.client.get(options_url, filters).json()["attributions"]], [new.pk])
        revised = self._record(
            binding, attribution_ids=[new.pk], supersedes_id=source.pk, source_version_key="v2",
            correction_reason="采用新确认归因", confirm=True,
        )
        result = calculate_performance_result(
            performance_input_id=revised.pk, supersedes_id=item.pk, correction_reason="采用新确认输入",
        )
        self.assertEqual(get_performance_item_amounts(confirm_performance_result(result.pk)).net_amount, Decimal("72"))
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("60"))
        self.assertEqual(source.sources.get().attribution_id, old.pk)

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_results_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_replaced_personal_reading_blocks_new_calculation_and_pending_result_confirmation(self):
        binding = self._binding("personal_gsv")
        _, old = self._attribution()
        source = self._record(binding, attribution_ids=[old.pk], confirm=True)
        result = calculate_performance_result(performance_input_id=source.pk)
        not_calculated = self._record(
            binding, input_key="another-period", source_record_key="another-period", attribution_ids=[old.pk],
            business_period_start=MONTH + timedelta(days=1), confirm=True,
        )
        results_url = "/api/preview/performance-results/"
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            before = self.client.get(results_url, {"period_month": MONTH}).json()
        self.assertEqual([entry["id"] for entry in before["sources"]], [not_calculated.pk])
        self.assertFalse(before["items"][0]["source_needs_review"])
        personal = self._revise_capture(old.gsv_source_capture, gsv="48.125")
        confirm_metric_capture(personal.pk)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            after = self.client.get(results_url, {"period_month": MONTH}).json()
            frozen = self.client.get(f"{results_url}{result.pk}/").json()
        self.assertEqual(after["sources"], [])
        self.assertTrue(after["items"][0]["source_needs_review"])
        self.assertEqual(frozen["calculation"]["input_revision_no"], 1)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            confirm_performance_result(result.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            calculate_performance_result(performance_input_id=not_calculated.pk)
        self.assertEqual(confirm_performance_input(source.pk).personal_gsv, Decimal("42.123456"))

    def test_generic_gsv_does_not_select_personal_or_brand_by_itself(self):
        binding = self._binding("gsv")
        _, revised = self._attribution()
        result = self._record(binding, attribution_ids=[revised.pk], monthly_metric_id=self.metrics[0].pk)
        self.assertEqual(result.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(result.personal_gsv)
        self.assertIsNone(result.extra_values)

    def test_same_role_period_cannot_confirm_two_independent_inputs(self):
        binding = self._binding("personal_gsv")
        _, attribution = self._attribution()
        original = self._record(binding, attribution_ids=[attribution.pk], confirm=True)
        duplicate = self._record(
            binding, attribution_ids=[attribution.pk], input_key="duplicate-input", source_record_key="duplicate-source",
            period_month=NEXT_MONTH,
        )
        with self.assertRaisesMessage(ValidationError, "已有已确认输入，请从原版本更正"):
            confirm_performance_input(duplicate.pk)

        corrected = self._record(
            binding, attribution_ids=[attribution.pk], supersedes_id=original.pk, source_version_key="v2",
            correction_reason="复核来源", confirm=True,
        )
        self.assertEqual(corrected.status_code, CONFIRMED)
        self.assertEqual(corrected.supersedes_id, original.pk)

    def test_corrected_binding_requires_current_version_for_new_adoption(self):
        original_binding = self._binding("project_gsv")
        original = self._record(original_binding, monthly_metric_id=self.metrics[0].pk, confirm=True)
        version = create_plan_version(
            plan_id=original_binding.plan_id, valid_from=MONTH, input_schema=[], parameter_values=[],
            expression={"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": "20"},
        )
        current = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk, role_code="HOST",
            valid_from=MONTH, samples=[{"inputs": {}, "expected": "20"}],
            supersedes_id=original_binding.pk, change_reason="复核直播间规则",
        )
        with self.assertRaisesMessage(ValidationError, "适用方案绑定已有确认更正"):
            assert_performance_input_sources_current(original.pk)
        with self.assertRaisesMessage(ValidationError, "已确认适用绑定"):
            self._record(original_binding, supersedes_id=original.pk, source_version_key="v2", correction_reason="更正")
        revised = self._record(current, supersedes_id=original.pk, source_version_key="v2", correction_reason="采用当前规则", confirm=True)
        self.assertEqual((revised.member_plan_id, revised.supersedes_id), (current.pk, original.pk))
        original.refresh_from_db()
        self.assertEqual((original.status_code, original.member_plan_id), (CONFIRMED, original_binding.pk))

    def test_delayed_input_stays_with_prior_employment_in_same_month_rehire(self):
        binding = self._binding("personal_gmv")
        _, revised = self._attribution()
        leave_employment(employment_id=self.host.pk, left_on=date(2026, 11, 9))
        current = rehire_employee(
            employee_id=self.host.employee_id, employee_no="HR03", hired_on=date(2026, 11, 10), assignment=self.assignment,
        )
        business = {
            "period_month": NEXT_MONTH, "business_period_end": date(2026, 11, 10), "attribution_ids": [revised.pk],
        }
        with self.assertRaisesMessage(ValidationError, "业绩发生期间须完整落在"):
            self._record(binding, employment_id=current.pk, **business)
        result = self._record(binding, **business, confirm=True)
        self.assertEqual(result.employment_id, self.host.pk)
        self.assertEqual(result.personal_gmv, Decimal("60"))
        self.assertEqual(list(list_performance_inputs(period_month=NEXT_MONTH, employment_id=self.host.pk)), [result])
        with self.assertRaisesMessage(ValidationError, "已有明确版本"):
            self._record(
                binding, plan_version_id=binding.plan_version_id + 1, input_key="different-plan",
                source_record_key="different-plan", **business,
            )

    def test_project_only_adopts_matching_brand_version(self):
        binding = self._binding("project_gsv", scope=MemberPlan.Scope.PROJECT, scope_id=self.projects[0].pk, role="MANAGER")
        options = {
            "employee_id": self.manager.employee_id, "employment_id": self.manager.pk,
            "member_id": self.managed_members[0].pk, "confirm": True,
        }
        with self.assertRaisesMessage(ValidationError, "同一品牌项目"):
            self._record(binding, monthly_metric_id=self.metrics[1].pk, **options)
        with self.assertRaisesMessage(ValidationError, "员工、角色、项目或直播间"):
            self._record(binding, monthly_metric_id=self.metrics[0].pk, **(options | {"member_id": self.room_member.pk}))
        result = self._record(binding, monthly_metric_id=self.metrics[0].pk, **options)
        self.assertEqual(result.status_code, CONFIRMED)
        self.assertEqual(result.monthly_metric_id, self.metrics[0].pk)
        self.assertEqual(result.extra_values["project_gsv"]["value"], "100.012345")
        self.assertIsNone(result.personal_gsv)

    def _settlement(self, key, *, confirm=True, **overrides):
        fields = {
            "project_id": self.projects[0].pk, "feedback_key": key, "financial_record_key": key,
            "business_period_month": MONTH, "settlement_period_month": NEXT_MONTH,
            "feedback_kind_code": "SETTLEMENT", "settlement_amount": "60.00", "occurred_at": self.start,
            "source_record_key": key, "source_version_key": "v1",
        }
        source = record_settlement_feedback(**(fields | overrides))
        return confirm_settlement_feedback(source.pk) if confirm else source

    def _settlement_version(self):
        plan = create_plan(plan_code="settlement", name="品牌整月结款")
        value = {"kind": "input", "code": "project_settlement"}
        tier = {
            "kind": "tier", "mode": "WHOLE", "selector": value, "base": value,
            "bands": [{"lower": None, "upper": None, "lower_inclusive": False, "upper_inclusive": False, "rate": "rate"}],
        }
        return create_plan_version(
            plan_id=plan.pk, valid_from=MONTH, engine_version=TIER_ENGINE_VERSION,
            input_schema=[{"code": code, "unit_code": "CNY", "value_type": "DECIMAL"}
                          for code in ("project_settlement", "target_settlement")],
            parameter_values=[{"code": "rate", "unit_code": "RATIO", "value_type": "DECIMAL", "value": "0.1"}],
            expression={"kind": "call", "operator": "MUL",
                        "arguments": [tier, {"kind": "completion", "code": "project_settlement_completion"}]},
        )

    def _settlement_binding(self, *, version=None, scope=MemberPlan.Scope.PROJECT):
        version = version or self._settlement_version()
        scope_id, role = {
            MemberPlan.Scope.PROJECT: (self.projects[0].pk, "MANAGER"),
            MemberPlan.Scope.ROOM: (self.room.pk, "HOST"),
            MemberPlan.Scope.MANAGED_PROJECTS: (self.manager.employee_id, "MANAGER"),
        }[scope]
        return confirm_member_plan(
            version_id=version.pk, scope_code=scope, scope_id=scope_id, role_code=role, valid_from=MONTH,
            samples=[{"inputs": {"project_settlement": "60.00", "target_settlement": "120.00"}, "expected": "3.00"}],
        )

    def _settlement_input(self, binding, **overrides):
        fields = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk,
                  "member_id": self.managed_members[0].pk}
        return self._record(binding, **(fields | overrides))

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()})
    def test_brand_settlement_completion_freezes_actual_target_and_review_history(self):
        binding = self._settlement_binding()
        actual = self._settlement("paid-60")
        target = confirm_monthly_target(record_monthly_target(
            project_id=self.projects[0].pk, period_month=MONTH, request_key="target-settlement", target_settlement="120.00",
        ).pk)
        monthly_metric = self.metrics[0]
        MonthlyMetric.objects.filter(pk=monthly_metric.pk).update(live_fact_invalidated_at=timezone.now())
        # 仅结款方案可以登记该月报候选，但不会采用它。
        options = {"settlement_feedback_id": actual.pk, "target_id": target.pk,
                   "monthly_metric_id": monthly_metric.pk,
                   "settlement_coverage_note": "对账单覆盖该品牌整个十一月。", "confirm": True}
        source = self._settlement_input(binding, **options)
        self.assertEqual(self._settlement_input(binding, **options).pk, source.pk)
        self.assertIsNone(source.monthly_metric_id)
        self.assertEqual(source.settlement_amount, Decimal("60.00"))
        self.assertEqual(source.target_id, target.pk)
        line = source.sources.get()
        self.assertEqual((line.settlement_feedback_id, line.covered_from, line.covered_to), (actual.pk, MONTH, NEXT_MONTH))
        manifest = source.extra_source_manifest["project_settlement"]
        self.assertEqual(manifest["settlement_period_month"], NEXT_MONTH.isoformat())
        self.assertEqual(manifest["coverage_note"], options["settlement_coverage_note"])
        item = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        trace = get_performance_component_snapshot(item.components.get())["completion_evaluation_snapshot"][0]
        self.assertEqual(trace["code"], "project_settlement_completion")
        self.assertEqual(Decimal(trace["ratio"]), Decimal("0.50"))
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("3.00"))

        revised = self._settlement(
            "paid-60", confirm=False, supersedes_id=actual.pk, source_version_key="v2", correction_reason="财务对账更正",
            settlement_amount="72.00",
        )
        assert_performance_input_sources_current(source.pk)
        confirm_settlement_feedback(revised.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            assert_performance_input_sources_current(source.pk)
        self.assertEqual(confirm_performance_result(item.pk).pk, item.pk)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("3.00"))
        replacement = self._settlement_input(binding, **(options | {
            "settlement_feedback_id": revised.pk, "source_version_key": "v2", "supersedes_id": source.pk,
            "correction_reason": "核对采用更正版", "settlement_coverage_note": "更正单覆盖该品牌整个十一月。",
        }))
        new_item = calculate_performance_result(performance_input_id=replacement.pk, supersedes_id=item.pk,
                                                correction_reason="按更正单重算")
        self.assertEqual(get_performance_item_amounts(new_item).net_amount, Decimal("4.32"))
        self.assertEqual(line.settlement_feedback_id, actual.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_settlement_requires_one_current_confirmed_same_brand_month_and_positive_target(self):
        version = self._settlement_version()
        for scope in (MemberPlan.Scope.ROOM, MemberPlan.Scope.MANAGED_PROJECTS):
            with self.subTest(scope=scope), self.assertRaisesMessage(ValidationError, "匹配单个品牌项目"):
                self._settlement_binding(version=version, scope=scope)
        binding = self._settlement_binding(version=version)
        actual = self._settlement("confirmed-zero", settlement_amount="0")
        invalid = (
            self._settlement("other-brand", project_id=self.projects[1].pk),
            self._settlement("other-month", business_period_month=NEXT_MONTH),
            self._settlement("draft", confirm=False),
            self._settlement("income-only", settlement_amount=None, recognized_income_amount="60.00"),
            self._settlement("collection", feedback_kind_code="COLLECTION", settlement_amount=None, collection_amount="60.00"),
        )
        for row in invalid:
            with self.subTest(key=row.feedback_key), self.assertRaisesMessage(ValidationError, "同一品牌整月"):
                self._settlement_input(binding, settlement_feedback_id=row.pk)
        with self.assertRaisesMessage(ValidationError, "同一品牌整月"):
            self._settlement_input(binding, settlement_feedback_id=actual.pk, business_period_end=MONTH + timedelta(days=10))
        zero = confirm_monthly_target(record_monthly_target(
            project_id=self.projects[0].pk, period_month=MONTH, request_key="zero-target", target_settlement="0",
        ).pk)
        query = {"employee_id": self.manager.employee_id, "member_plan_id": binding.pk,
                 "business_period_start": MONTH, "business_period_end": NEXT_MONTH}
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            options = self.client.get("/api/preview/performance-input-options/", query).json()
        self.assertEqual(options["targets"], [])
        self.assertEqual([row["id"] for row in options["settlement_feedbacks"]], [actual.pk])
        self.assertIn("结算月 2026-12", options["settlement_feedbacks"][0]["label"])
        pending = self._settlement_input(binding, settlement_feedback_id=actual.pk, target_id=zero.pk)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIn("覆盖说明", pending.incomplete_reason)
        self.assertIn("大于零", pending.incomplete_reason)
        self.assertIsNone(pending.settlement_amount)
        with self.assertRaises(ValidationError):
            confirm_performance_input(pending.pk)
        target = confirm_monthly_target(record_monthly_target(
            project_id=self.projects[0].pk, period_month=MONTH, request_key="positive-target", target_settlement="120",
            supersedes_id=zero.pk, change_reason="确认正数目标",
        ).pk)
        source = self._settlement_input(
            binding, settlement_feedback_id=actual.pk, target_id=target.pk, source_version_key="v2", supersedes_id=pending.pk,
            correction_reason="补齐整月依据及目标", settlement_coverage_note="明确零结款，账单覆盖整月。", confirm=True,
        )
        self.assertEqual(source.settlement_amount, Decimal("0.00"))
        self.assertEqual(source.sources.get().adopted_value, Decimal("0"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            source.sources.update(settlement_feedback=None)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            options = self.client.get("/api/preview/performance-input-options/", query).json()
            inputs = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()
        self.assertEqual([row["id"] for row in options["targets"]], [target.pk])
        self.assertEqual(inputs["items"][0]["settlement_feedback_id"], actual.pk)
        self.assertEqual(inputs["items"][0]["sources"][0]["financial_record_key"], "confirmed-zero")

    def test_room_brand_sources_need_current_version(self):
        binding = self._binding("project_gsv")
        old = self.metrics[0]
        pending = self._record(binding, monthly_metric_id=old.pk)
        new = self._month_metric_revision(old, "120.123456")
        assert_performance_input_sources_current(pending.pk)
        confirm_monthly_metric(new.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            confirm_performance_input(pending.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            self._record(binding, monthly_metric_id=old.pk)
        with self.assertRaisesMessage(ValidationError, "采用当前确认版本"):
            self._record(binding, input_key="fresh-input", source_record_key="fresh-input", monthly_metric_id=old.pk)
        fixed = self._record(
            binding, monthly_metric_id=new.pk, supersedes_id=pending.pk, source_version_key="v2", correction_reason="采用新月实绩",
            confirm=True,
        )
        self.assertEqual(fixed.monthly_metric_id, new.pk)

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_latest_invalidated_month_does_not_offer_older_rollup_or_invalidate_independent_gsv(self):
        self._check_latest_invalidated_month("no_live", "无实播依据已失效")

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_live_fact_correction_blocks_brand_spend_but_keeps_gsv_and_personal_spend(self):
        self._check_latest_invalidated_month("live_fact", "实播依据已有确认更正")

    def _check_latest_invalidated_month(self, invalidation, message):
        month_metric = confirm_monthly_metric(self._month_metric_revision(self.metrics[0], "120").pk)
        MonthlyMetric.objects.filter(pk=month_metric.pk).update(total_gmv="500", total_ad_spend="40")
        spend_binding = self._binding("project_ad_spend", scope=MemberPlan.Scope.PROJECT,
                                      scope_id=self.projects[0].pk, role="MANAGER")
        manager = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk,
                   "member_id": self.managed_members[0].pk}
        spend_input = self._record(spend_binding, monthly_metric_id=month_metric.pk, confirm=True, **manager)
        result = calculate_performance_result(performance_input_id=spend_input.pk)

        codes = ("project_gsv", "personal_ad_spend")
        gsv_plan = create_plan(plan_code="test_gsv_and_personal_spend", name="独立 GSV 与个人消耗")
        version = create_plan_version(
            plan_id=gsv_plan.pk, valid_from=MONTH, parameter_values=[],
            input_schema=[{"code": code, "unit_code": "CNY", "value_type": "DECIMAL"} for code in codes],
            expression={"kind": "call", "operator": "ADD", "arguments": [{"kind": "input", "code": code} for code in codes]},
        )
        gsv_binding = confirm_member_plan(version_id=version.pk, scope_code="ROOM", scope_id=self.room.pk, role_code="HOST",
                                          valid_from=MONTH, samples=[{"inputs": dict.fromkeys(codes, "10"), "expected": "20"}])
        _, attribution = self._attribution(attributed_ad_spend="24")
        gsv_input = self._record(gsv_binding, input_key="test-gsv", source_record_key="test-gsv", monthly_metric_id=month_metric.pk,
                                 attribution_ids=[attribution.pk], confirm=True)
        self.assertEqual(gsv_input.ad_spend_amount, Decimal("24"))

        # 精确标记由项目管理服务产生，此处验证绩效消费方的处理。
        MonthlyMetric.objects.filter(pk=month_metric.pk).update(**{f"{invalidation}_invalidated_at": timezone.now()})
        with self.assertRaisesMessage(ValidationError, message):
            confirm_performance_result(result.pk)
        self.assertEqual(confirm_performance_input(spend_input.pk).pk, spend_input.pk)
        assert_performance_input_sources_current(gsv_input.pk)
        self.assertEqual(get_performance_item_amounts(calculate_performance_result(performance_input_id=gsv_input.pk)).net_amount,
                         Decimal("144.00"))
        with self.assertRaisesMessage(ValidationError, message):
            self._record(spend_binding, input_key="new-spend", source_record_key="new-spend", monthly_metric_id=month_metric.pk,
                         **manager)
        with self.assertRaisesMessage(ValidationError, "采用当前确认版本"):
            self._record(spend_binding, input_key="old-spend", source_record_key="old-spend", monthly_metric_id=self.metrics[0].pk,
                         **manager)

        window = {"business_period_start": MONTH, "business_period_end": NEXT_MONTH}
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            rows = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"]
            spend_options = self.client.get("/api/preview/performance-input-options/", {
                **window, "member_plan_id": spend_binding.pk, "employee_id": self.manager.employee_id,
            }).json()
            gsv_options = self.client.get("/api/preview/performance-input-options/", {
                **window, "member_plan_id": gsv_binding.pk, "employee_id": self.host.employee_id,
            }).json()
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id[spend_input.pk]["stale_monthly_metric_ids"], [month_metric.pk])
        self.assertEqual(by_id[spend_input.pk][f"{invalidation}_invalidated_monthly_metric_ids"], [month_metric.pk])
        self.assertEqual(by_id[gsv_input.pk]["stale_monthly_metric_ids"], [])
        self.assertEqual(Decimal(by_id[spend_input.pk]["ad_spend_amount"]), Decimal("40"))
        self.assertEqual(spend_options["monthly_metrics"], [])
        self.assertEqual(spend_options["monthly_metric_requires_no_live_review"], invalidation == "no_live")
        self.assertEqual(spend_options["monthly_metric_requires_live_fact_review"], invalidation == "live_fact")
        self.assertFalse(gsv_options[f"monthly_metric_requires_{invalidation}_review"])
        self.assertEqual([choice["id"] for choice in gsv_options["monthly_metrics"]], [month_metric.pk])
        self.assertIn("GMV、消耗待复核", gsv_options["monthly_metrics"][0]["label"])
        self.assertNotIn("消耗 40", gsv_options["monthly_metrics"][0]["label"])

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_managed_input_invalidates_only_adopted_gmv_line_and_keeps_confirmed_result(self):
        self._check_managed_input_invalidated_gmv("no_live", "无实播依据已失效")

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_managed_live_fact_correction_marks_only_adopted_brand_and_keeps_confirmed_result(self):
        self._check_managed_input_invalidated_gmv("live_fact", "实播依据已有确认更正")

    def _check_managed_input_invalidated_gmv(self, invalidation, message):
        MonthlyMetric.objects.filter(pk__in=[metric.pk for metric in self.metrics]).update(total_gmv="200")
        binding = self._binding("project_gmv", scope=MemberPlan.Scope.MANAGED_PROJECTS,
                                scope_id=self.manager.employee_id, role="MANAGER")
        scopes = [ManagedProjectSource(member.pk, MONTH, NEXT_MONTH, metric.pk)
                  for member, metric in zip(self.managed_members, self.metrics)]
        manager = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk, "member_id": None}
        original = self._record(binding, managed_projects=scopes, confirm=True, **manager)
        result = confirm_performance_result(calculate_performance_result(performance_input_id=original.pk).pk)

        first, second = self.metrics
        MonthlyMetric.objects.filter(pk=first.pk).update(**{f"{invalidation}_invalidated_at": timezone.now()})
        with self.assertRaisesMessage(ValidationError, message):
            assert_performance_input_sources_current(original.pk)
        self.assertEqual(confirm_performance_result(result.pk).pk, result.pk)
        self.assertEqual(get_performance_item_amounts(result).net_amount, Decimal("400.00"))
        with self.assertRaisesMessage(ValidationError, message):
            self._record(binding, managed_projects=scopes, input_key="new-gmv", source_record_key="new-gmv", **manager)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            rows = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"]
            options = self.client.get("/api/preview/performance-input-options/", {
                "business_period_start": MONTH, "business_period_end": NEXT_MONTH,
                "member_plan_id": binding.pk, "employee_id": self.manager.employee_id,
            }).json()["managed_projects"]
        self.assertEqual(rows[0][f"{invalidation}_invalidated_monthly_metric_ids"], [first.pk])
        by_member = {row["id"]: row for row in options}
        affected, unaffected = (by_member[member.pk] for member in self.managed_members)
        self.assertTrue(affected[f"monthly_metric_requires_{invalidation}_review"])
        self.assertEqual(affected["monthly_metrics"], [])
        self.assertFalse(unaffected[f"monthly_metric_requires_{invalidation}_review"])
        self.assertEqual([choice["id"] for choice in unaffected["monthly_metrics"]], [second.pk])

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_personal_only_input_does_not_adopt_or_invalidate_on_unused_brand_month_revision(self):
        binding = self._binding("personal_gsv")
        _, attribution = self._attribution()
        old = self.metrics[0]
        result = self._record(binding, attribution_ids=[attribution.pk], monthly_metric_id=old.pk)
        confirm_monthly_metric(self._month_metric_revision(old, "120").pk)
        self.assertEqual(confirm_performance_input(result.pk).personal_gsv, Decimal("42.123456"))
        self.assertIsNone(result.monthly_metric_id)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            row = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"][0]
        self.assertEqual(row["stale_monthly_metric_ids"], [])
        self.assertEqual(row["requested_monthly_metric_id"], old.pk)

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_managed_month_versions_freeze_by_brand_even_when_confirmed_gsv_is_unchanged(self):
        binding = self._binding("project_gsv", scope=MemberPlan.Scope.MANAGED_PROJECTS, scope_id=self.manager.employee_id, role="MANAGER")
        scopes = [ManagedProjectSource(member.pk, MONTH, NEXT_MONTH, metric.pk)
                  for member, metric in zip(self.managed_members, self.metrics)]
        manager = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk, "member_id": None}
        first = self._record(binding, managed_projects=scopes, confirm=True, **manager)
        new = self._month_metric_revision(self.metrics[0], "100.012345")
        assert_performance_input_sources_current(first.pk)
        confirm_monthly_metric(new.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            assert_performance_input_sources_current(first.pk)
        with self.assertRaisesMessage(ValidationError, "采用当前确认版本"):
            self._record(binding, managed_projects=scopes, supersedes_id=first.pk, source_version_key="v2",
                         correction_reason="保留品牌和期间", **manager)
        self.assertEqual(confirm_performance_input(first.pk).pk, first.pk)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            row = self.client.get("/api/preview/performance-inputs/", {"period_month": MONTH}).json()["items"][0]
            options = self.client.get("/api/preview/performance-input-options/", {
                "employee_id": self.manager.employee_id, "member_plan_id": binding.pk,
                "business_period_start": MONTH, "business_period_end": NEXT_MONTH,
            }).json()["managed_projects"]
        self.assertEqual(row["stale_monthly_metric_ids"], [self.metrics[0].pk])
        choices = {entry["id"]: [source["id"] for source in entry["monthly_metrics"]] for entry in options}
        self.assertEqual(choices, {self.managed_members[0].pk: [new.pk], self.managed_members[1].pk: [self.metrics[1].pk]})
        revised_scopes = [ManagedProjectSource(self.managed_members[0].pk, MONTH, NEXT_MONTH, new.pk), scopes[1]]
        corrected = self._record(
            binding, managed_projects=revised_scopes, supersedes_id=first.pk, source_version_key="v2",
            correction_reason="只更换同值的新确认实绩版本", confirm=True, **manager,
        )
        self.assertEqual(corrected.extra_values, first.extra_values)
        self.assertEqual(set(corrected.sources.exclude(monthly_metric=None).values_list("monthly_metric_id", flat=True)),
                         {new.pk, self.metrics[1].pk})
        self.assertEqual(set(first.sources.exclude(monthly_metric=None).values_list("monthly_metric_id", flat=True)),
                         {self.metrics[0].pk, self.metrics[1].pk})

    @override_settings(
        ROOT_URLCONF="apps.pm.tests.performance_results_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
    )
    def test_managed_target_change_filters_unconsumed_input_and_keeps_other_brand_target(self):
        binding = self._binding("target_gsv", scope=MemberPlan.Scope.MANAGED_PROJECTS,
                                scope_id=self.manager.employee_id, role="MANAGER")
        old = [
            confirm_monthly_target(record_monthly_target(
                project_id=project.pk, period_month=MONTH, request_key=f"hr-target-{index}", target_gsv=str(100 + index),
            ).pk)
            for index, project in enumerate(self.projects)
        ]
        manager = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk, "member_id": None}
        scopes = [ManagedProjectSource(member.pk, MONTH, NEXT_MONTH, target_id=target.pk)
                  for member, target in zip(self.managed_members, old)]
        first = self._record(binding, managed_projects=scopes, confirm=True, **manager)
        self.assertEqual(first.target_amount, Decimal("201"))
        new = record_monthly_target(
            project_id=self.projects[0].pk, period_month=MONTH, request_key="hr-target-correct",
            supersedes_id=old[0].pk, change_reason="核对月度目标", target_gsv="75",
        )
        results_url = "/api/preview/performance-results/"
        database_name = "mboss_model_test_0123456789ab"
        with patch.dict(settings.DATABASES["default"], NAME=database_name):
            before = self.client.get(results_url, {"period_month": MONTH}).json()
        self.assertEqual([row["id"] for row in before["sources"]], [first.pk])
        confirm_monthly_target(new.pk)
        with patch.dict(settings.DATABASES["default"], NAME=database_name):
            after = self.client.get(results_url, {"period_month": MONTH}).json()
        self.assertEqual(after["sources"], [])
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            calculate_performance_result(performance_input_id=first.pk)
        revised_scopes = [ManagedProjectSource(self.managed_members[0].pk, MONTH, NEXT_MONTH, target_id=new.pk), scopes[1]]
        revised = self._record(binding, managed_projects=revised_scopes, source_version_key="v2", supersedes_id=first.pk,
                               correction_reason="只更正首个品牌的月度目标", confirm=True, **manager)
        self.assertEqual(revised.target_amount, Decimal("176"))
        self.assertEqual(get_performance_item_amounts(calculate_performance_result(performance_input_id=revised.pk)).net_amount,
                         Decimal("176"))

    def test_managed_projects_require_full_coverage_and_freeze_selected_versions(self):
        binding = self._binding(
            "project_gsv", scope=MemberPlan.Scope.MANAGED_PROJECTS, scope_id=self.manager.employee_id, role="MANAGER",
        )
        scopes = [ManagedProjectSource(member.pk, MONTH, NEXT_MONTH, metric.pk)
                  for member, metric in zip(self.managed_members, self.metrics)]
        options = {"employee_id": self.manager.employee_id, "employment_id": self.manager.pk, "member_id": None}
        pending = self._record(binding, managed_projects=scopes[:1], **options)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(pending.extra_values)
        self.assertEqual(pending.sources.filter(source_kind_code=PerformanceInputSource.Kind.MANAGED_SCOPE).count(), 1)

        result = self._record(
            binding, managed_projects=scopes, source_version_key="v2", supersedes_id=pending.pk,
            correction_reason="补齐全部管理项目", confirm=True, **options,
        )
        self.assertEqual(result.extra_values["project_gsv"]["value"], "300.135801")
        self.assertIsNone(result.member_id)
        self.assertIsNone(result.monthly_metric_id)
        self.assertEqual(set(result.sources.exclude(monthly_metric=None).values_list("monthly_metric_id", flat=True)),
                         {metric.pk for metric in self.metrics})

        draft = self._record(
            binding, managed_projects=scopes, source_version_key="v3", supersedes_id=result.pk,
            correction_reason="待复核新版", **options,
        )
        Project.objects.filter(pk=self.projects[1].pk).update(ends_on=date(2026, 11, 15))
        with self.assertRaisesMessage(ValidationError, "管理范围已变化"):
            confirm_performance_input(draft.pk)
        self.assertEqual(confirm_performance_input(result.pk).extra_values["project_gsv"]["value"], "300.135801")
