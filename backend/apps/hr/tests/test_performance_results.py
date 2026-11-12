"""复核实际绩效、加密快照、来源修订和正式金额边界。"""

from base64 import b64encode
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, MemberPlan, RecordStatus
from apps.hr.performance_result_models import PerformanceItem, PerformanceItemSource
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import FeedbackSource, confirm_payroll_adjustment, record_payroll_adjustment
from apps.hr.services.performance import (
    TIER_ENGINE_VERSION, confirm_member_plan, create_configured_plan_version, create_plan, create_plan_version,
    trial_plan_breakdown, trial_plan_version,
)
from apps.hr.services.performance_inputs import assert_performance_input_sources_current, record_performance_input
from apps.hr.services.performance_results import (
    calculate_performance_result, confirm_performance_result, get_performance_component_snapshot,
    get_performance_item_amounts, get_performance_item_snapshot, list_performance_results,
)
from apps.hr.services.special_events import confirm_special_event, record_special_event
from apps.org.models import Department
from apps.pm.models import Client, MonthlyMetric, MonthlyTarget, Project, ProjectVersion
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric, record_project_member
from apps.pm.services.project_lifecycle import confirm_monthly_target, record_monthly_target


MONTH = date(2026, 11, 1)
END = date(2026, 12, 1)
CONFIRMED = RecordStatus.CONFIRMED
CALCULATION = {
    "kind": "call", "operator": "MUL",
    "arguments": [{"kind": "input", "code": "project_gsv"}, {"kind": "parameter", "code": "rate"}],
}
ALWAYS = {"kind": "constant", "value_type": "BOOLEAN", "unit_code": "BOOLEAN", "value": True}


def constant(value, unit="CNY"):
    return {"kind": "constant", "value_type": "DECIMAL", "unit_code": unit, "value": value}


def call(operator, *arguments):
    return {"kind": "call", "operator": operator, "arguments": list(arguments)}


def comparison(operator, left, right):
    return {"kind": "compare", "operator": operator, "left": left, "right": right}


def rule(code, expression, condition=ALWAYS):
    return {"code": code, "condition": condition, "expression": expression}


def component(code, rules, *, match="EXACTLY_ONE", no_match="INCOMPLETE", contribution="ADD", unit="CNY"):
    return {"code": code, "name": code, "match_policy": match, "no_match_policy": no_match,
            "contribution": contribution, "unit_code": unit, "negative_policy": "INCOMPLETE", "rules": rules}


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()})
class PerformanceResultTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="ops", name="运营")
        cls.employment = hire_employee(
            full_name="测试经理", employee_no="P001", hired_on=MONTH,
            assignment=AssignmentDetails(department.pk, "部门经理", Assignment.EmploymentType.REGULAR),
        )
        client = Client.objects.create(
            client_code="C2026110001", code_month=MONTH, sequence_no=1, name="测试客户",
            create_request_key="result-client", create_request_fingerprint="a" * 64,
        )
        cls.project = Project.objects.create(
            client=client, department=department, starts_on=MONTH, project_code="P2026110001", code_month=MONTH,
            sequence_no=1, name="绩效品牌", create_request_key="result-project", create_request_fingerprint="b" * 64,
        )
        cls.project_version = ProjectVersion.objects.create(
            project=cls.project, revision_no=1, effective_from_at=datetime(2026, 11, 1, tzinfo=timezone.get_default_timezone()),
            department=department, department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        cls.member = record_project_member(
            project_id=cls.project.pk, employee_id=cls.employment.employee_id, role_code="MANAGER", valid_from=MONTH,
        )

    def metric(self, value, *, revision=1, previous=None):
        return MonthlyMetric.objects.create(
            project=self.project, project_version=self.project_version, period_month=MONTH, final_gsv=value,
            revision_no=revision, supersedes=previous, source_system_code="PM", source_record_key="result-metric",
            source_version_key=f"v{revision}", source_line_key="ROOT", live_duration_seconds=3600,
            input_manifest_digest="c" * 64, input_manifest={}, status_code=CONFIRMED, confirmed_at=timezone.now(),
        )

    def binding(self, *, expression=CALCULATION, parameters=None, expected="0.50"):
        plan = create_plan(plan_code="performance_result_plan", name="结果方案")
        version = create_plan_version(
            plan_id=plan.pk, valid_from=MONTH, expression=expression,
            input_schema=[{"code": "project_gsv", "unit_code": "CNY", "value_type": "DECIMAL"}],
            parameter_values=parameters if parameters is not None else [
                {"code": "rate", "unit_code": "RATIO", "value_type": "DECIMAL", "value": "0.005"},
            ],
        )
        return confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.PROJECT, scope_id=self.project.pk, role_code="MANAGER",
            valid_from=MONTH, samples=[{"inputs": {"project_gsv": "100"}, "expected": expected}],
        )

    @transaction.atomic
    def tier(self, mode, bands, *, completion=False):
        plan = create_plan(plan_code="performance_tier_plan", name="分档佣金")
        gsv = {"kind": "input", "code": "project_gsv"}
        expression = {"kind": "tier", "mode": mode, "selector": gsv, "base": gsv, "bands": bands}
        definitions = [{"code": "project_gsv", "unit_code": "CNY", "value_type": "DECIMAL"}]
        if completion:
            expression = {"kind": "call", "operator": "MUL", "arguments": [
                expression, {"kind": "completion", "code": "project_gsv_completion"},
            ]}
            definitions.append({"code": "target_gsv", "unit_code": "CNY", "value_type": "DECIMAL"})
        return create_plan_version(
            plan_id=plan.pk, valid_from=MONTH, engine_version=TIER_ENGINE_VERSION,
            input_schema=definitions,
            parameter_values=[{"code": "r1", "unit_code": "RATIO", "value_type": "DECIMAL", "value": "0.01"},
                              {"code": "r2", "unit_code": "RATIO", "value_type": "DECIMAL", "value": "0.02"}],
            expression=expression,
        )

    def bind_tier(self, version, sample_value, expected):
        return confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.PROJECT, scope_id=self.project.pk, role_code="MANAGER",
            valid_from=MONTH, samples=[{"inputs": {"project_gsv": sample_value}, "expected": expected}],
        )

    def test_progressive_tier_preserves_exact_source_and_traces_each_band(self):
        version = self.tier("PROGRESSIVE", [
            {"lower": "0", "upper": "100", "lower_inclusive": True, "upper_inclusive": False, "rate": "r1"},
            {"lower": "100", "upper": None, "lower_inclusive": True, "upper_inclusive": False, "rate": "r2"},
        ])
        self.assertEqual(trial_plan_version(version_id=version.pk, inputs={"project_gsv": "100"}), Decimal("1.00"))
        binding = self.bind_tier(version, "150", "2.00")
        source = self.adopted_input(binding, self.metric("150.123456"))
        item = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("2.00"))
        trace = get_performance_component_snapshot(item.components.get())["tier_evaluation_snapshot"][0]
        self.assertEqual([Decimal(band["base"]) for band in trace["bands"]], [Decimal("100"), Decimal("50.123456")])

    def test_whole_tier_rejects_overlap_and_leaves_configured_gap_pending(self):
        first = {"lower": None, "upper": "100", "lower_inclusive": False, "upper_inclusive": True, "rate": "r1"}
        second = {"lower": "100", "upper": None, "lower_inclusive": True, "upper_inclusive": False, "rate": "r2"}
        with self.assertRaisesMessage(ValidationError, "相互不重叠"):
            self.tier("WHOLE", [first, second])
        version = self.tier("WHOLE", [first, {**second, "lower": "110"}])
        binding = self.bind_tier(version, "110", "2.20")
        source = self.adopted_input(binding, self.metric("105"))
        item = calculate_performance_result(performance_input_id=source.pk)
        self.assertEqual(item.status_code, RecordStatus.INCOMPLETE)
        self.assertIn("未命中", item.incomplete_reason)
        self.assertIsNone(get_performance_item_amounts(item).net_amount)

    def test_brand_gsv_completion_uses_confirmed_target_and_zero_target_is_pending(self):
        version = self.tier("WHOLE", [
            {"lower": None, "upper": "100", "lower_inclusive": False, "upper_inclusive": False, "rate": "r1"},
            {"lower": "100", "upper": None, "lower_inclusive": True, "upper_inclusive": False, "rate": "r2"},
        ], completion=True)
        binding = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.PROJECT, scope_id=self.project.pk, role_code="MANAGER",
            valid_from=MONTH, samples=[{"inputs": {"project_gsv": "100", "target_gsv": "200"}, "expected": "1.00"}],
        )
        metric = self.metric("100")
        target = MonthlyTarget.objects.create(project=self.project, period_month=MONTH, submitted_on=MONTH,
                                              original_budget_payload={}, target_gsv="200", status_code=CONFIRMED, confirmed_at=timezone.now())
        source = self.adopted_input(binding, metric, target_id=target.pk)
        first = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        trace = get_performance_component_snapshot(first.components.get())
        self.assertEqual(trace["tier_evaluation_snapshot"][0]["bands"][0]["position"], 2)
        self.assertEqual(Decimal(trace["completion_evaluation_snapshot"][0]["ratio"]), Decimal("0.50"))
        self.assertEqual(get_performance_item_amounts(first).net_amount, Decimal("1.00"))

        zero = record_monthly_target(
            project_id=self.project.pk, period_month=MONTH, request_key="zero-confirmed-target",
            supersedes_id=target.pk, change_reason="确认实际目标", target_gsv="0",
        )
        assert_performance_input_sources_current(source.pk)
        confirm_monthly_target(zero.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            assert_performance_input_sources_current(source.pk)
        self.assertEqual(calculate_performance_result(performance_input_id=source.pk).pk, first.pk)
        self.assertEqual(confirm_performance_result(first.pk).pk, first.pk)
        corrected = self.adopted_input(binding, metric, target_id=zero.pk, supersedes_id=source.pk,
                                       source_version_key="v2", correction_reason="确认实际目标")
        pending = calculate_performance_result(performance_input_id=corrected.pk, supersedes_id=first.pk, correction_reason="目标更正")
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIn("目标为零", pending.incomplete_reason)
        self.assertIsNone(get_performance_item_amounts(pending).net_amount)

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_results_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_new_confirmed_month_fact_blocks_pending_result_and_future_preview_adoption(self):
        binding = self.binding()
        metric = self.metric("100")
        source = self.adopted_input(binding, metric)
        pending = calculate_performance_result(performance_input_id=source.pk)
        updated = record_monthly_metric(
            project_id=self.project.pk, project_version_id=self.project_version.pk, period_month=MONTH,
            source_system_code="PM", source_record_key=metric.source_record_key, source_version_key="v2",
            source_line_key="ROOT", live_duration_seconds=3600, input_manifest={}, final_gsv="125",
            gsv_confirmation_note="品牌月度核对",
        )
        self.assertEqual(calculate_performance_result(performance_input_id=source.pk).pk, pending.pk)
        confirm_monthly_metric(updated.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            calculate_performance_result(performance_input_id=source.pk)
        with self.assertRaisesMessage(ValidationError, "已有确认更正"):
            confirm_performance_result(pending.pk)
        results_url = "/api/preview/performance-results/"
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            payload = self.client.get(results_url, {"period_month": MONTH}).json()
            details = self.client.get(f"{results_url}{pending.pk}/").json()
        self.assertEqual(payload["sources"], [])
        self.assertTrue(payload["items"][0]["source_needs_review"])
        self.assertTrue(details["source_needs_review"])
        self.assertEqual(details["net_amount"], "0.50")
        corrected = self.adopted_input(
            binding, updated, supersedes_id=source.pk, source_version_key="v2", correction_reason="采用更正后的品牌月实绩",
        )
        result = calculate_performance_result(
            performance_input_id=corrected.pk, supersedes_id=pending.pk, correction_reason="采用更正后的绩效输入",
        )
        self.assertEqual(get_performance_item_amounts(confirm_performance_result(result.pk)).net_amount, Decimal("0.63"))

    def adopted_input(self, binding, metric, **options):
        values = {
            "input_key": "result-input", "employee_id": self.employment.employee_id, "employment_id": self.employment.pk,
            "member_id": self.member.pk, "member_plan_id": binding.pk, "plan_version_id": binding.plan_version_id,
            "period_month": MONTH, "business_period_start": MONTH, "business_period_end": END,
            "source_system_code": "MANUAL", "source_record_key": "result-input-source", "source_version_key": "v1",
            "monthly_metric_id": metric.pk, "confirm": True,
        }
        return record_performance_input(**(values | options))

    def configured(self, components, *, inputs=("project_gsv",), parameters=()):
        plan = create_plan(plan_code="configured_result", name="组合绩效")
        return create_configured_plan_version(
            plan_id=plan.pk, valid_from=MONTH,
            input_schema=[{"code": code, "unit_code": "CNY", "value_type": "DECIMAL"} for code in inputs],
            parameter_values=list(parameters), components=components,
        )

    def test_configured_plan_executes_nested_conditions_and_freezes_rounded_components(self):
        gsv = {"kind": "input", "code": "project_gsv"}
        eligible = {"kind": "logic", "operator": "AND", "arguments": [
            comparison("GTE", gsv, constant("100")),
            {"kind": "logic", "operator": "NOT", "arguments": [comparison("LT", gsv, constant("80"))]},
        ]}
        version = self.configured([
            component("commission", [
                rule("qualified", call("MUL", gsv, constant("0.05", "RATIO")), eligible),
                rule("fallback", call("DIV", constant("20"), constant("0", "RATIO"))),
            ], match="FIRST_MATCH"),
            component("additions", [rule("bonus_a", constant("0.005")), rule("bonus_b", constant("0.005"))], match="ALL_MATCH"),
            component("deduction", [
                rule("take_share", call("MUL", {"kind": "component", "code": "commission"}, constant("0.1", "RATIO"))),
            ], contribution="DEDUCT"),
        ])
        inputs = {"project_gsv": "100.123456"}
        amount, trial = trial_plan_breakdown(version_id=version.pk, inputs=inputs)
        self.assertEqual(amount, Decimal("4.52"))
        self.assertEqual([step.snapshot["amount"] for step in trial.components], ["5.01", "0.01", "0.50"])
        binding = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.PROJECT, scope_id=self.project.pk, role_code="MANAGER",
            valid_from=MONTH, samples=[{"inputs": inputs, "expected": "4.52"}],
        )
        source = self.adopted_input(binding, self.metric(inputs["project_gsv"]))
        result = confirm_performance_result(calculate_performance_result(performance_input_id=source.pk).pk)
        values = get_performance_item_amounts(result)
        self.assertEqual((values.gross_amount, values.deduction_amount, values.net_amount),
                         (Decimal("5.02"), Decimal("0.50"), Decimal("4.52")))
        self.assertEqual(result.calculation_version, "HR_PERFORMANCE_RESULT_COMPONENTS_1")
        stored = list(result.components.all())
        snapshots = [get_performance_component_snapshot(row) for row in stored]
        self.assertEqual(snapshots[0]["rule_evaluation_snapshot"][0]["raw_value"], "5.00617280")
        self.assertIsNone(snapshots[0]["rule_evaluation_snapshot"][1]["matched"])
        self.assertEqual(snapshots[2]["prior_components_snapshot"]["commission"]["value"], "5.01")
        self.assertNotIn(b"5.00617280", bytes(stored[0].amount_ciphertext))
        version.rules.filter(rule_code="qualified").update(calculation_expression=constant("200"))
        with self.assertRaisesMessage(ValidationError, "确认摘要不一致"):
            trial_plan_version(version_id=version.pk, inputs=inputs)
        self.assertEqual(confirm_performance_result(result.pk).pk, result.pk)
        self.assertEqual(calculate_performance_result(performance_input_id=source.pk).pk, result.pk)
        self.assertEqual(get_performance_component_snapshot(stored[0]), snapshots[0])

    def test_configured_plan_rejects_forward_references_and_mismatched_condition_units(self):
        with self.assertRaisesMessage(ValidationError, "未执行的计算项"):
            self.configured([
                component("first", [rule("first_rule", {"kind": "component", "code": "second"})]),
                component("second", [rule("second_rule", constant("5"))]),
            ])
        plan = create_plan(plan_code="different_units", name="非法单位")
        with self.assertRaisesMessage(ValidationError, "比较两侧须同类型和单位"):
            create_configured_plan_version(plan_id=plan.pk, valid_from=MONTH, input_schema=[], parameter_values=[], components=[
                component("first", [rule("first_rule", constant("2"), comparison("GTE", constant("1"), constant("1", "RATIO")))]),
            ])

    def test_configured_plan_reports_ambiguity_and_explicit_zero_separately(self):
        gsv = {"kind": "input", "code": "project_gsv"}
        large = comparison("GTE", gsv, constant("100"))
        version = self.configured([
            component("single", [rule("always", constant("3")), rule("ambiguous", constant("4"), large)]),
            component("optional", [rule("bonus", constant("5"), large)], no_match="ZERO"),
        ])
        with self.assertRaisesMessage(ValidationError, "明确提供每项已声明输入"):
            trial_plan_version(version_id=version.pk, inputs={})
        complete, run = trial_plan_breakdown(version_id=version.pk, inputs={"project_gsv": "99"})
        self.assertEqual(complete, Decimal("3"))
        self.assertEqual(run.components[1].snapshot["amount"], "0.00")
        self.assertTrue(run.components[1].snapshot["explicit_no_match_zero"])
        self.assertFalse(run.components[1].snapshot["rule_evaluation_snapshot"][0]["selected"])
        pending, run = trial_plan_breakdown(version_id=version.pk, inputs={"project_gsv": "100"})
        self.assertIsNone(pending)
        self.assertEqual(run.components[0].status, "ERROR")
        self.assertEqual(run.components[1].snapshot["amount"], "5.00")
        binding = self.bind_tier(version, "99", "3.00")
        result = calculate_performance_result(performance_input_id=self.adopted_input(binding, self.metric("100")).pk)
        self.assertEqual(result.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(get_performance_item_amounts(result).net_amount)
        with self.assertRaises(ValidationError):
            confirm_performance_result(result.pk)

    def test_configured_information_ratio_and_lazy_if_remain_separate_from_pay(self):
        gsv = {"kind": "input", "code": "project_gsv"}
        ratio = {"kind": "component", "code": "share"}
        condition = {"kind": "logic", "operator": "OR", "arguments": [
            comparison("EQ", ratio, constant("0.50", "RATIO")),
            comparison("EQ", ratio, constant("1", "RATIO")),
        ]}
        version = self.configured([
            component("share", [rule("ratio", call("DIV", gsv, constant("200")))], contribution="INFORMATION", unit="RATIO"),
            component("payout", [rule("matched_share", call("IF", condition, constant("4"),
                                                           call("DIV", constant("5"), constant("0", "RATIO"))))]),
        ])
        amount, trial = trial_plan_breakdown(version_id=version.pk, inputs={"project_gsv": "100"})
        self.assertEqual(amount, Decimal("4.00"))
        self.assertEqual(Decimal(trial.components[0].snapshot["result_value"]), Decimal("0.5"))
        self.assertIsNone(trial.components[0].snapshot["amount"])
        pending, trial = trial_plan_breakdown(version_id=version.pk, inputs={"project_gsv": "0"})
        self.assertIsNone(pending)
        self.assertIn("分母为零", trial.failure)
        self.assertTrue(trial.components[1].snapshot["rule_evaluation_snapshot"][0]["selected"])

    @override_settings(ROOT_URLCONF="apps.pm.tests.performance_results_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_configured_preview_accepts_structured_plan_and_returns_per_item_trial(self):
        url = "/api/preview/performance-plans/"
        body = {"method": "CONFIGURED", "plan_code": "api_components", "plan_name": "接口方案", "valid_from": MONTH.isoformat(),
                "input_codes": [], "components": [component("fixed", [rule("fixed_rule", constant("5"))])]}
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            response = self.client.post(url, body, content_type="application/json")
            self.assertEqual(response.status_code, 201)
            version_id = response.json()["id"]
            self.assertEqual(response.json()["method"], "CONFIGURED")
            trial = self.client.post(f"{url}{version_id}/trial/", {"inputs": {}}, content_type="application/json")
            self.assertEqual(trial.status_code, 200)
        payload = trial.json()
        self.assertEqual(payload["amount"], "5.00")
        self.assertEqual(payload["status_code"], "CALCULATED")
        self.assertEqual(payload["components"][0]["rules"],
                         [{"code": "fixed_rule", "matched": True, "selected": True, "value": "5"}])

    def test_result_preserves_precision_encrypted_rule_evidence_and_replay(self):
        binding = self.binding()
        source = self.adopted_input(binding, self.metric("100.999900"))
        result = calculate_performance_result(performance_input_id=source.pk)
        self.assertEqual(calculate_performance_result(performance_input_id=source.pk).pk, result.pk)
        self.assertEqual(result.status_code, RecordStatus.DRAFT)
        self.assertEqual(result.member_plan_id, binding.pk)
        self.assertEqual(result.plan_version_id, binding.plan_version_id)
        self.assertEqual(result.employment_id, self.employment.pk)
        self.assertEqual(result.sources.get().source_kind_code, PerformanceItemSource.Kind.INPUT)
        self.assertEqual(result.sources.get().performance_input_id, source.pk)
        self.assertEqual(get_performance_item_snapshot(result)["performance_input_id"], source.pk)
        self.assertNotIn(b'"net_amount"', bytes(result.amount_ciphertext))
        self.assertEqual(get_performance_item_amounts(result).net_amount, Decimal("0.50"))
        component = result.components.get()
        trace = get_performance_component_snapshot(component)
        self.assertEqual(Decimal(trace["unrounded_value"]), Decimal("0.504999500"))
        self.assertEqual(trace["rule_evaluation_snapshot"][0]["rule_id"], binding.plan_version.rules.get().pk)
        self.assertNotIn(b'"unrounded_value"', bytes(component.amount_ciphertext))

        confirmed = confirm_performance_result(result.pk)
        self.assertEqual(confirmed.status_code, CONFIRMED)
        self.assertEqual(confirm_performance_result(result.pk).confirmed_at, confirmed.confirmed_at)
        self.assertEqual(list(list_performance_results(period_month=MONTH, employment_id=self.employment.pk)), [confirmed])

    def test_new_confirmed_input_requires_new_result_and_old_evidence_survives(self):
        binding = self.binding()
        metric = self.metric("100")
        original_source = self.adopted_input(binding, metric)
        original = confirm_performance_result(calculate_performance_result(performance_input_id=original_source.pk).pk)
        newer_source = self.adopted_input(
            binding, self.metric("200", revision=2, previous=metric), supersedes_id=original_source.pk,
            source_version_key="v2", correction_reason="经营来源更新",
        )
        with self.assertRaisesMessage(ValidationError, "指定最新的绩效结果"):
            calculate_performance_result(performance_input_id=newer_source.pk)
        corrected = calculate_performance_result(
            performance_input_id=newer_source.pk, supersedes_id=original.pk, correction_reason="经营来源更新",
        )
        self.assertEqual(corrected.item_key, original.item_key)
        self.assertEqual(corrected.revision_no, 2)
        self.assertEqual(corrected.supersedes_id, original.pk)
        self.assertEqual(get_performance_item_amounts(corrected).net_amount, Decimal("1.00"))
        self.assertEqual(get_performance_item_amounts(original).net_amount, Decimal("0.50"))
        self.assertEqual(calculate_performance_result(performance_input_id=original_source.pk).pk, original.pk)

    def test_unconfirmed_input_and_negative_unsupported_formula_cannot_be_paid(self):
        expression = {"kind": "call", "operator": "SUB", "arguments": [
            {"kind": "input", "code": "project_gsv"},
            {"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": "2"},
        ]}
        binding = self.binding(expression=expression, parameters=[], expected="98")
        metric = self.metric("1")
        draft = self.adopted_input(binding, metric, confirm=False)
        with self.assertRaisesMessage(ValidationError, "已确认的绩效输入"):
            calculate_performance_result(performance_input_id=draft.pk)
        source = self.adopted_input(binding, metric)
        result = calculate_performance_result(performance_input_id=source.pk)
        self.assertEqual(result.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(get_performance_item_amounts(result).net_amount)
        self.assertEqual(Decimal(get_performance_component_snapshot(result.components.get())["unrounded_value"]), Decimal("-1"))
        with self.assertRaises(ValidationError):
            confirm_performance_result(result.pk)

    def test_confirmed_personal_special_amount_without_pool_assumptions(self):
        base = {"period_month": MONTH, "occurred_on": MONTH, "source_system_code": "MANUAL",
                "source_version_key": "v1", "source_reference": "专项确认凭据", "beneficiary_employment_id": self.employment.pk}
        event = confirm_special_event(record_special_event(
            **base, event_type_code="MANUAL", source_record_key="manual-personal", manual_amount="-12.34",
        ).pk)
        result = confirm_performance_result(calculate_performance_result(special_event_id=event.pk).pk)
        self.assertEqual(result.category_code, PerformanceItem.Category.MANUAL)
        self.assertEqual(result.special_event_id, event.pk)
        amounts = get_performance_item_amounts(result)
        self.assertEqual((amounts.gross_amount, amounts.deduction_amount, amounts.net_amount),
                         (Decimal(0), Decimal("12.34"), Decimal("-12.34")))

        event = confirm_special_event(record_special_event(
            **base, event_type_code="FINANCE_REWARD", source_record_key="finance-pool", pool_amount="1000",
        ).pk)
        pending = calculate_performance_result(special_event_id=event.pk)
        self.assertEqual(pending.status_code, RecordStatus.INCOMPLETE)
        self.assertIsNone(get_performance_item_amounts(pending).net_amount)

    def test_special_fact_already_used_in_confirmed_payroll_adjustment_cannot_confirm_twice(self):
        event = confirm_special_event(record_special_event(
            event_type_code="MANUAL", period_month=MONTH, occurred_on=MONTH, source_system_code="MANUAL",
            source_record_key="single-use", source_version_key="v1", source_reference="个人专项单",
            beneficiary_employment_id=self.employment.pk, manual_amount="100",
        ).pk)
        item = calculate_performance_result(special_event_id=event.pk)
        adjustment = record_payroll_adjustment(
            employment_id=self.employment.pk, period_month=MONTH, category_code="REWARD", amount="100",
            reason="工资级专项奖励", source=FeedbackSource("MANUAL", "adjustment-1", "v1"), special_event_id=event.pk,
        )
        confirm_payroll_adjustment(adjustment.pk)
        with self.assertRaisesMessage(ValidationError, "已经确认为工资级调整"):
            confirm_performance_result(item.pk)
