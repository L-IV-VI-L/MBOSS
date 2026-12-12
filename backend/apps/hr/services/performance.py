"""配置并试算首版项目绩效方案，保留经确认的适用关系。"""

import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from apps.hr.models import (
    Employee,
    MemberPlan,
    PerformancePlan,
    PerformancePlanComponent,
    PerformancePlanRule,
    PerformancePlanVersion,
    RecordStatus,
)
from apps.pm.models import Project, ProjectMember, ProjectRoom
from kit.money import add, d, div, mul, round_money, sub


SCHEMA_VERSION = "HR_RULE_V1"
ENGINE_VERSION = "HR_RULE_V1_SAMPLE_1"
TIER_ENGINE_VERSION = "HR_RULE_V1_TIERS_1"
CONFIGURED_ENGINE_VERSION = "HR_RULE_V1_COMPONENTS_1"
SUPPORTED_ENGINE_VERSIONS = (ENGINE_VERSION, TIER_ENGINE_VERSION, CONFIGURED_ENGINE_VERSION)
COMPLETION_METRICS = {
    "project_gsv_completion": ("project_gsv", "target_gsv"),
    "project_settlement_completion": ("project_settlement", "target_settlement"),
}
ROUNDING_POLICY = "HALF_UP"
PERSONAL_MONTH_ROI = "personal_month_roi"
MAX_DEPTH = 8
MAX_VARIABLES = 16
MAX_SAMPLES = 16
MAX_BANDS = 8
MAX_AMOUNT = Decimal("10000000000000000")
# 最多 128 个输入节点，每个节点最多 24 个有效十进制数位。
WORKING_PRECISION = 4096
UNITS = {"CNY", "RATIO"}
ROOM_ROLES = {"HOST", "CONTROL", "CONTENT", "OPERATOR", "PM"}
MANAGEMENT_ROLES = {"MANAGER", "GENERAL_MANAGER", "DEPUTY_GENERAL_MANAGER"}
SCOPE_FIELDS = {
    MemberPlan.Scope.ROOM: "project_room_id",
    MemberPlan.Scope.PROJECT: "project_id",
    MemberPlan.Scope.MANAGED_PROJECTS: "manager_employee_id",
}
COMPONENT = {
    "component_code": "performance",
    "name": "绩效金额",
    "evaluation_order": 1,
    "match_policy_code": "EXACTLY_ONE",
    "no_match_policy_code": "INCOMPLETE",
    "aggregation_code": "SELECT_ONE",
    "output_kind_code": "MONEY",
    "unit_code": "CNY",
    "contribution_code": "ADD",
    "rounding_policy_code": ROUNDING_POLICY,
    "negative_result_policy_code": "INCOMPLETE",
    "is_enabled": True,
}
RULE = {
    "line_no": 1,
    "rule_code": "performance",
    "priority": 1,
    "is_enabled": True,
    "condition_expression": {"kind": "constant", "value_type": "BOOLEAN", "unit_code": "BOOLEAN", "value": True},
}


def _decimal(value, *, max_places=8):
    if isinstance(value, str) and len(value) > max(48, max_places + 18):
        raise ValidationError("试算数值过长。")
    if type(value) is int and value.bit_length() > 54:
        raise ValidationError("试算数值超出有效范围。")
    try:
        result = d(value)
    except (TypeError, ValueError):
        raise ValidationError("试算数值必须是有效的十进制数。") from None
    if not result.is_finite() or result.copy_abs() >= MAX_AMOUNT or result.as_tuple().exponent < -max_places:
        raise ValidationError("试算数值超出有效范围或支持精度。")
    return result


def performance_input_decimal(code, value):
    """月 ROI 保存整月除法的有效精度，以免选档前先舍入跨过费率边界。"""
    return _decimal(value, max_places=64 if code in (PERSONAL_MONTH_ROI, "project_salary_multiple") else 8)


def _code(value, limit=48):
    if not isinstance(value, str) or len(value) > limit or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise ValidationError("配置编码必须以英文字母开头，并使用英文字母、数字或下划线。")
    return value


def _definitions(items, *, parameter):
    if not isinstance(items, list) or len(items) > MAX_VARIABLES:
        raise ValidationError("输入及参数必须是有限的定义列表。")
    keys = {"code", "value_type", "unit_code"}
    if parameter:
        keys.add("value")
    definitions = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != keys or item["value_type"] != "DECIMAL":
            raise ValidationError("定义必须使用支持的 DECIMAL 字段。")
        code = _code(item["code"])
        unit = item["unit_code"]
        if not isinstance(unit, str) or unit not in UNITS or code in definitions:
            raise ValidationError("定义单位不受支持或编码重复。")
        definitions[code] = (_decimal(item["value"]) if parameter else None, unit)
    return definitions


class NoMatchingTier(ValidationError):
    """业务指标没有适用档位，不能推定为零。"""


class UndefinedCompletionRate(ValidationError):
    """完成率目标值未形成可计算的分母。"""


def plan_completion_codes(version):
    """从方案的固定表达式读取各自采用的完成率。"""
    def codes(node):
        if isinstance(node, dict):
            if node.get("kind") == "completion" and isinstance(node.get("code"), str):
                yield node["code"]
            else:
                for value in node.values():
                    yield from codes(value)
        elif isinstance(node, list):
            for child in node:
                yield from codes(child)

    return sorted({
        code for rule in version.rules.all()
        for expression in (rule.condition_expression, rule.calculation_expression)
        for code in codes(expression)
    })


def _evaluate_completion(node, references, trace):
    if set(node) != {"kind", "code"} or not isinstance(node["code"], str) or node["code"] not in COMPLETION_METRICS:
        raise ValidationError("完成率须选用已支持的同口径实际与目标指标。")
    actual_code, target_code = COMPLETION_METRICS[node["code"]]
    values = references["input"]
    if any(code not in values or values[code][1] != "CNY" for code in (actual_code, target_code)):
        raise ValidationError("完成率需要同口径、同期间的实际与目标金额。")
    actual, target = values[actual_code][0], values[target_code][0]
    if actual is None or target is None:
        return None, "RATIO"
    if target <= 0:
        message = "品牌结款目标须大于零。" if node["code"] == "project_settlement_completion" else "完成率目标须大于零。"
        raise UndefinedCompletionRate(message, code=node["code"])
    ratio = div(actual, target, quantize=False)
    if trace is not None:
        trace.append({"kind": "completion", "code": node["code"], "actual": format(actual, "f"),
                      "target": format(target, "f"), "ratio": format(ratio, "f")})
    return ratio, "RATIO"


def _tier_bands(items, parameters, mode):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BANDS:
        raise ValidationError("请提供至少一档且不超过八档的佣金配置。")
    bands = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"lower", "upper", "lower_inclusive", "upper_inclusive", "rate"}:
            raise ValidationError("档位须明确上下界、边界取等和费率参数。")
        lower = None if item["lower"] is None else _decimal(item["lower"])
        upper = None if item["upper"] is None else _decimal(item["upper"])
        includes_lower, includes_upper = item["lower_inclusive"], item["upper_inclusive"]
        if type(includes_lower) is not bool or type(includes_upper) is not bool or (
            (lower is None and includes_lower) or (upper is None and includes_upper)
            or (lower is not None and upper is not None and lower >= upper)
        ):
            raise ValidationError("档位上下界或边界取等无效。")
        rate_code = _code(item["rate"])
        if rate_code not in parameters:
            raise ValidationError("档位费率须引用已定义的比例参数。")
        rate, unit = parameters[rate_code]
        if unit != "RATIO" or rate < 0:
            raise ValidationError("档位费率须为明确的非负比例。")
        if bands:
            previous_upper, previous_includes_upper = bands[-1][1], bands[-1][3]
            if lower is None or previous_upper is None or lower < previous_upper or (
                lower == previous_upper and includes_lower and previous_includes_upper
            ):
                raise ValidationError("档位须按下界排列且相互不重叠，包括共用边界。")
            if mode == "PROGRESSIVE" and (lower != previous_upper or includes_lower == previous_includes_upper):
                raise ValidationError("累进档位须连续覆盖，且共用边界必须恰好归属一档。")
        elif mode == "PROGRESSIVE" and (lower != 0 or not includes_lower):
            raise ValidationError("累进档位须从包含零的区间开始，免计部分请显式配置零费率。")
        bands.append((lower, upper, includes_lower, includes_upper, rate_code, rate))
    return bands


def _tier_contains(band, value):
    lower, upper, includes_lower, includes_upper, _, _ = band
    return (lower is None or value > lower or (value == lower and includes_lower)) and (
        upper is None or value < upper or (value == upper and includes_upper)
    )


def _evaluate_tier(node, references, depth, trace, *, evaluate=None):
    if set(node) != {"kind", "mode", "selector", "base", "bands"} or node["mode"] not in ("WHOLE", "PROGRESSIVE"):
        raise ValidationError("请选择全额选档或超额累进，并明确选档指标和计提基数。")
    mode = node["mode"]
    if evaluate is None:
        def evaluate(expression, child_depth):
            return _evaluate(expression, references, child_depth, engine_version=TIER_ENGINE_VERSION, trace=trace)
    selector, selector_unit = evaluate(node["selector"], depth + 1)
    base, base_unit = evaluate(node["base"], depth + 1)
    if selector_unit not in UNITS or base_unit != "CNY" or (mode == "PROGRESSIVE" and node["selector"] != node["base"]):
        raise ValidationError("累进选档与计提基数须相同，佣金基数须为金额。")
    bands = _tier_bands(node["bands"], references["parameter"], mode)
    if selector is None or base is None:
        return None, base_unit
    matched = [index for index, band in enumerate(bands) if _tier_contains(band, selector)]
    if not matched:
        raise NoMatchingTier("指标未命中已配置档位。")
    last = matched[0]
    if mode == "WHOLE":
        contributions = [(last, base, mul(base, bands[last][5]))]
    else:
        contributions = []
        for index, band in enumerate(bands[:last + 1]):
            lower, upper, _, _, _, rate = band
            covered = sub(base if upper is None else min(upper, base), lower)
            contributions.append((index, covered, mul(covered, rate)))
    if trace is not None:
        trace.append({
            "kind": "tier", "mode": mode, "selector": format(selector, "f"), "base": format(base, "f"),
            "bands": [{"position": index + 1, "rate_code": bands[index][4], "rate": format(bands[index][5], "f"),
                       "base": format(covered, "f"), "amount": format(amount, "f")} for index, covered, amount in contributions],
        })
    return add(*(amount for _, _, amount in contributions)), base_unit


def _evaluate(node, references, depth=1, *, engine_version=ENGINE_VERSION, trace=None):
    """校验并解释有限的数值树。验证阶段未知输入以 None 表示。"""

    if depth > MAX_DEPTH or not isinstance(node, dict):
        raise ValidationError("算式结构无效或嵌套过深。")
    kind = node.get("kind")
    if kind == "tier" and engine_version == TIER_ENGINE_VERSION:
        return _evaluate_tier(node, references, depth, trace)
    if kind == "completion" and engine_version == TIER_ENGINE_VERSION:
        return _evaluate_completion(node, references, trace)
    if kind in ("input", "parameter") and set(node) == {"kind", "code"}:
        code = _code(node["code"])
        if code not in references[kind]:
            raise ValidationError("算式引用了未声明的输入或参数。")
        return references[kind][code]
    if kind == "constant" and set(node) == {"kind", "value_type", "unit_code", "value"}:
        unit = node["unit_code"]
        if node["value_type"] != "DECIMAL" or not isinstance(unit, str) or unit not in UNITS:
            raise ValidationError("常量必须使用支持的十进制类型和单位。")
        return _decimal(node["value"]), unit
    if kind != "call" or set(node) != {"kind", "operator", "arguments"}:
        raise ValidationError("存在不受支持的算式节点。")
    operator, arguments = node["operator"], node["arguments"]
    if operator not in ("ADD", "SUB", "MUL") or not isinstance(arguments, list) or len(arguments) != 2:
        raise ValidationError("算式只支持接受两个参数的 ADD、SUB 或 MUL。")
    (left, left_unit), (right, right_unit) = (
        _evaluate(argument, references, depth + 1, engine_version=engine_version, trace=trace) for argument in arguments
    )
    if operator == "MUL":
        if "RATIO" not in (left_unit, right_unit):
            raise ValidationError("乘法必须包含一个无量纲比例。")
        unit = right_unit if left_unit == "RATIO" else left_unit
    elif left_unit != right_unit:
        raise ValidationError("加减法两侧单位必须一致。")
    else:
        unit = left_unit
    if left is None or right is None:
        return None, unit
    operation = {"ADD": add, "SUB": sub, "MUL": mul}[operator]
    return operation(left, right), unit


def _digest(input_schema, parameter_values, expression, engine_version=ENGINE_VERSION, role_merge_policy=None):
    configuration = {
        "schema_version": SCHEMA_VERSION,
        "engine_version": engine_version,
        "input_schema": input_schema,
        "parameter_values": parameter_values,
        "component": COMPONENT,
        "rule": {**RULE, "calculation_expression": expression},
    }
    # 未配置汇总的历史版本沿用原摘要格式。
    if role_merge_policy is not None:
        configuration["role_merge_policy"] = role_merge_policy
    return _configuration_digest(configuration)


def _configuration_digest(configuration):
    try:
        encoded = json.dumps(configuration, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ValidationError("结构化配置必须由可持久化的 JSON 值组成。") from None
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _period(valid_from, valid_to):
    if type(valid_from) is not date or (valid_to is not None and (type(valid_to) is not date or valid_to <= valid_from)):
        raise ValidationError("有效期间须采用有效的左闭右开日期区间。")


def _contains(start, end, valid_from, valid_to):
    return start <= valid_from and (end is None or (valid_to is not None and valid_to <= end))


def _overlapping(queryset, valid_from, valid_to):
    queryset = queryset.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=valid_from))
    if valid_to is not None:
        queryset = queryset.filter(valid_from__lt=valid_to)
    return queryset


def _required(queryset, message):
    record = queryset.first()
    if record is None:
        raise ValidationError(message)
    return record


def create_plan(*, plan_code, name, actor_id=None):
    """登记可独立引用的项目绩效方案。"""

    _code(plan_code, 32)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 128:
        raise ValidationError("方案名称须填写且不超过 128 个字符。")
    return PerformancePlan.objects.create(
        plan_code=plan_code,
        name=name.strip(),
        plan_category_code=PerformancePlan.Category.PROJECT,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )


def normalize_role_merge_policy(policy):
    """校验并固定同一房间的角色集合及互斥优先顺序。"""
    if policy is None:
        return None
    if not isinstance(policy, dict) or set(policy) != {"policy_code", "policy_revision", "project_room_id", "mode", "role_codes"}:
        raise ValidationError("请选择完整的角色汇总规则。")
    code = _code(policy["policy_code"], 32).upper()
    revision, room_id, mode, roles = (policy[field] for field in ("policy_revision", "project_room_id", "mode", "role_codes"))
    if type(revision) is not int or not 1 <= revision <= 2**31 - 1 or type(room_id) is not int or not 1 <= room_id <= 2**63 - 1:
        raise ValidationError("请选择有效的规则版本和品牌直播间。")
    if (mode not in ("ADD", "MUTEX") or not isinstance(roles, list) or not 2 <= len(roles) <= len(ROOM_ROLES)
        or any(not isinstance(role, str) or role not in ROOM_ROLES for role in roles) or len(roles) != len(set(roles))):
        raise ValidationError("角色汇总须选择至少两个不同的直播间业务角色和有效方式。")
    return {"policy_code": code, "policy_revision": revision, "project_room_id": room_id, "mode": mode,
            "role_codes": sorted(roles) if mode == "ADD" else list(roles)}


def _ensure_room_policy_consistent(policy):
    if policy is None:
        return
    room_id = policy["project_room_id"]
    project_id = ProjectRoom.objects.filter(pk=room_id).values_list("project_id", flat=True).first()
    # 与方案绑定一致，调用方先锁方案，再锁项目，串行确认同房间的规则身份。
    _required(Project.objects.select_for_update().filter(pk=project_id), "品牌项目不存在。")
    _required(ProjectRoom.objects.filter(pk=room_id, status_code=RecordStatus.CONFIRMED), "请选择已确认的品牌直播间。")
    copies = PerformancePlanVersion.objects.filter(
        role_merge_policy__project_room_id=room_id, role_merge_policy__policy_code=policy["policy_code"],
        role_merge_policy__policy_revision=policy["policy_revision"],
    ).values_list("role_merge_policy", flat=True)
    if any(copy != policy for copy in copies):
        raise ValidationError("同直播间的相同规则编号和版本已有不同定义，请沿用原规则或登记新版本。")


@transaction.atomic
def create_plan_version(*, plan_id, valid_from, expression, input_schema, parameter_values,
                        valid_to=None, engine_version=ENGINE_VERSION, role_merge_policy=None, actor_id=None):
    """登记一项金额计算的草稿版本，发布以绑定样例确认作为前提。"""

    _period(valid_from, valid_to)
    if engine_version not in (ENGINE_VERSION, TIER_ENGINE_VERSION):
        raise ValidationError("所选规则引擎版本尚未启用。")
    inputs = _definitions(input_schema, parameter=False)
    parameters = _definitions(parameter_values, parameter=True)
    with localcontext() as context:
        context.prec = WORKING_PRECISION
        _, unit = _evaluate(expression, {"input": inputs, "parameter": parameters}, engine_version=engine_version)
    if unit != "CNY":
        raise ValidationError("绩效计算项须输出金额。")
    policy = normalize_role_merge_policy(role_merge_policy)
    digest = _digest(input_schema, parameter_values, expression, engine_version, policy)
    plan = _required(PerformancePlan.objects.select_for_update().filter(pk=plan_id, is_active=True), "方案不可用。")
    _ensure_room_policy_consistent(policy)
    last_version = plan.versions.aggregate(number=Max("version_no"))["number"] or 0
    version = plan.versions.create(
        version_no=last_version + 1,
        valid_from=valid_from,
        valid_to=valid_to,
        schema_version=SCHEMA_VERSION,
        engine_version=engine_version,
        rounding_policy_code=ROUNDING_POLICY,
        input_schema=input_schema,
        parameter_values=parameter_values,
        role_merge_policy=policy,
        configuration_digest=digest,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    component = version.components.create(**COMPONENT, created_by_id=actor_id, updated_by_id=actor_id)
    version.rules.create(
        **RULE,
        component=component,
        calculation_expression=expression,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )
    return version


def _components_digest(input_schema, parameter_values, components, role_merge_policy=None):
    return _configuration_digest({
        "schema_version": SCHEMA_VERSION, "engine_version": CONFIGURED_ENGINE_VERSION,
        "input_schema": input_schema, "parameter_values": parameter_values,
        "role_merge_policy": role_merge_policy, "components": components,
    })


@transaction.atomic
def create_configured_plan_version(*, plan_id, valid_from, input_schema, parameter_values, components,
                                   valid_to=None, role_merge_policy=None, actor_id=None):
    """登记包含多个有序计算项与条件规则的新方案草稿。"""
    from apps.hr.services.configured_performance import normalize_components

    _period(valid_from, valid_to)
    normalized = normalize_components(components, input_schema, parameter_values)
    policy = normalize_role_merge_policy(role_merge_policy)
    digest = _components_digest(input_schema, parameter_values, normalized, policy)
    plan = _required(PerformancePlan.objects.select_for_update().filter(pk=plan_id, is_active=True), "方案不可用。")
    _ensure_room_policy_consistent(policy)
    last_version = plan.versions.aggregate(number=Max("version_no"))["number"] or 0
    version = plan.versions.create(
        version_no=last_version + 1, valid_from=valid_from, valid_to=valid_to, schema_version=SCHEMA_VERSION,
        engine_version=CONFIGURED_ENGINE_VERSION, rounding_policy_code=ROUNDING_POLICY, input_schema=input_schema,
        parameter_values=parameter_values, role_merge_policy=policy, configuration_digest=digest,
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    for component_fields, rules in normalized:
        component = PerformancePlanComponent.objects.create(
            plan_version=version, **component_fields, created_by_id=actor_id, updated_by_id=actor_id,
        )
        PerformancePlanRule.objects.bulk_create([
            PerformancePlanRule(plan_version=version, component=component, **rule, created_by_id=actor_id, updated_by_id=actor_id)
            for rule in rules
        ])
    return version


def _configured_components(version):
    from apps.hr.services.configured_performance import COMPONENT_FIELDS, MAX_COMPONENTS, MAX_TOTAL_RULES, RULE_FIELDS

    components = list(version.components.order_by("evaluation_order")[:MAX_COMPONENTS + 1])
    rules = list(version.rules.order_by("priority", "line_no")[:MAX_TOTAL_RULES + 1])
    if not 1 <= len(components) <= MAX_COMPONENTS or not 1 <= len(rules) <= MAX_TOTAL_RULES:
        raise ValidationError("方案计算项或规则超出当前支持范围。")
    by_component = {component.pk: [] for component in components}
    for rule in rules:
        if rule.component_id not in by_component:
            raise ValidationError("方案规则引用的计算项不属于本版本。")
        by_component[rule.component_id].append(rule)
    configured = [(component, by_component[component.pk]) for component in components]
    stored = [
        ({field: getattr(component, field) for field in COMPONENT_FIELDS},
         [{field: getattr(rule, field) for field in RULE_FIELDS} for rule in component_rules])
        for component, component_rules in configured
    ]
    if _components_digest(version.input_schema, version.parameter_values, stored, version.role_merge_policy) != version.configuration_digest:
        raise ValidationError("计算项和规则与该方案版本的确认摘要不一致。")
    return configured


def _configuration(version):
    if (
        version.schema_version != SCHEMA_VERSION
        or version.engine_version not in SUPPORTED_ENGINE_VERSIONS
        or version.rounding_policy_code != ROUNDING_POLICY
        or version.calculation_kind_code != PerformancePlanVersion.CalculationKind.CONFIGURED
    ):
        raise ValidationError("此方案版本的规则配置超出当前试算支持范围。")
    if normalize_role_merge_policy(version.role_merge_policy) != version.role_merge_policy:
        raise ValidationError("角色汇总规则与方案版本的标准配置不一致。")
    if version.engine_version == CONFIGURED_ENGINE_VERSION:
        return _configured_components(version)
    components = list(version.components.all()[:2])
    rules = list(version.rules.all()[:2])
    if len(components) != 1 or len(rules) != 1:
        raise ValidationError("当前试算只支持一个计算项及一个无条件分支。")
    component, rule = components[0], rules[0]
    if rule.component_id != component.pk or any(getattr(component, key) != value for key, value in COMPONENT.items()):
        raise ValidationError("计算项与该方案版本的配置不一致。")
    if any(getattr(rule, key) != value for key, value in RULE.items()):
        raise ValidationError("分支与该方案版本的配置不一致。")
    expression = rule.calculation_expression
    if _digest(version.input_schema, version.parameter_values, expression, version.engine_version,
               version.role_merge_policy) != version.configuration_digest:
        raise ValidationError("方案配置已变更，请重新登记方案版本。")
    return expression


def _trial(version, expression, inputs):
    definitions = _definitions(version.input_schema, parameter=False)
    parameters = _definitions(version.parameter_values, parameter=True)
    if not isinstance(inputs, dict) or set(inputs) != set(definitions):
        raise ValidationError("试算必须明确提供每项已声明输入，缺失值不能按零处理。")
    values = {code: (performance_input_decimal(code, inputs[code]), unit) for code, (_, unit) in definitions.items()}
    if version.engine_version == CONFIGURED_ENGINE_VERSION:
        from apps.hr.services.configured_performance import execute_components

        run = execute_components(expression, values, parameters)
        return run.net, {code: format(value, "f") for code, (value, _) in values.items()}, run
    with localcontext() as context:
        context.prec = WORKING_PRECISION
        amount, unit = _evaluate(expression, {"input": values, "parameter": parameters}, engine_version=version.engine_version)
        if unit != "CNY" or amount < 0 or amount >= MAX_AMOUNT:
            raise ValidationError("试算金额为负数或超出支持范围。")
        result = round_money(amount)
    if result >= MAX_AMOUNT:
        raise ValidationError("试算金额落分后超出支持范围。")
    return result, {code: format(value, "f") for code, (value, _) in values.items()}, None


def _verified_samples(version, expression, samples, *, stored=False):
    if not isinstance(samples, list) or not 1 <= len(samples) <= MAX_SAMPLES:
        raise ValidationError("确认方案须提供至少一个样例及预期金额。")
    keys = {"inputs", "expected", "actual"} if stored else {"inputs", "expected"}
    verified = []
    for sample in samples:
        if not isinstance(sample, dict) or set(sample) != keys:
            raise ValidationError("试算样例结构不完整。")
        expected = _decimal(sample["expected"])
        actual, inputs, run = _trial(version, expression, sample["inputs"])
        if actual is None:
            raise ValidationError(run.failure)
        if expected != actual or (stored and _decimal(sample["actual"]) != actual):
            raise ValidationError("试算金额与所选方案的复算结果不一致。")
        verified.append({"inputs": inputs, "expected": format(expected, "f"), "actual": str(actual)})
    return verified


def trial_plan_version(*, version_id, inputs):
    """使用显式样例试算指定版本，不读取或推算实际经营来源。"""

    result, run = trial_plan_breakdown(version_id=version_id, inputs=inputs)
    if result is None:
        raise ValidationError(run.failure)
    return result


def trial_plan_breakdown(*, version_id, inputs):
    """返回样例的分项执行结果，缺失输入仍须由试算人补充。"""
    version = _required(
        PerformancePlanVersion.objects.filter(pk=version_id, status_code__in=(RecordStatus.DRAFT, RecordStatus.CONFIRMED)),
        "方案版本不可试算。",
    )
    result, _, run = _trial(version, _configuration(version), inputs)
    return result, run


def _scope_key(scope_code, scope_id, role_code):
    if not isinstance(scope_code, str) or scope_code not in SCOPE_FIELDS or type(scope_id) is not int or scope_id <= 0:
        raise ValidationError("必须选择有效的绩效适用范围。")
    roles = ROOM_ROLES if scope_code == MemberPlan.Scope.ROOM else MANAGEMENT_ROLES
    if not isinstance(role_code, str) or role_code not in roles:
        raise ValidationError("业务角色不适用该绩效范围。")
    return {"scope_code": scope_code, SCOPE_FIELDS[scope_code]: scope_id, "role_code": role_code}


def _lock_scope(scope_code, scope_id, role_code, valid_from, valid_to):
    if scope_code == MemberPlan.Scope.MANAGED_PROJECTS:
        _required(Employee.objects.select_for_update().filter(pk=scope_id), "管理人员不存在。")
        relationships = ProjectMember.objects.filter(
            employee_id=scope_id, project_room__isnull=True, role_code=role_code, status_code=RecordStatus.CONFIRMED,
        )
        for relationship in _overlapping(relationships, valid_from, valid_to).select_related("project"):
            project = relationship.project
            start = max(valid_from, relationship.valid_from, project.starts_on)
            # 角色和绑定截止日排他，品牌项目结束日仍属于项目期间。
            if any(end is not None and end <= start for end in (valid_to, relationship.valid_to)):
                continue
            if project.ends_on is None or project.ends_on >= start:
                return
        raise ValidationError("指定期间缺少已确认的有效项目级管理关系。")

    project_id = scope_id
    if scope_code == MemberPlan.Scope.ROOM:
        project_id = ProjectRoom.objects.filter(pk=scope_id).values_list("project_id", flat=True).first()
    project = _required(Project.objects.select_for_update().filter(pk=project_id), "品牌项目不存在。")
    project_end = project.ends_on + timedelta(days=1) if project.ends_on and project.ends_on < date.max else None
    if not _contains(project.starts_on, project_end, valid_from, valid_to):
        raise ValidationError("适用期间须在品牌项目期间内。")
    if scope_code == MemberPlan.Scope.ROOM:
        room = _required(
            ProjectRoom.objects.select_for_update().filter(pk=scope_id, project=project, status_code=RecordStatus.CONFIRMED),
            "直播间尚无已确认的项目关联。",
        )
        if not _contains(room.valid_from, room.valid_to, valid_from, valid_to):
            raise ValidationError("适用期间须在项目直播间关联有效期内。")


def _effective_bindings(scope):
    # 历史绑定保留确认状态及试算证据，当前解析排除已被确认修订替代的版本。
    return MemberPlan.objects.filter(**scope, status_code=RecordStatus.CONFIRMED).exclude(
        revisions__status_code=RecordStatus.CONFIRMED,
    )


@transaction.atomic
def confirm_member_plan(*, version_id, scope_code, scope_id, role_code, valid_from, samples, valid_to=None,
                        supersedes_id=None, change_reason=None, actor_id=None):
    """复算样例并确认适用关系，首次确认时同时固定方案版本。"""

    _period(valid_from, valid_to)
    scope = _scope_key(scope_code, scope_id, role_code)
    plan_id = PerformancePlanVersion.objects.filter(pk=version_id).values_list("plan_id", flat=True).first()
    plan = _required(PerformancePlan.objects.select_for_update().filter(pk=plan_id, is_active=True), "方案不可用。")
    version = _required(
        plan.versions.select_for_update().filter(pk=version_id, status_code__in=(RecordStatus.DRAFT, RecordStatus.CONFIRMED)),
        "方案版本不可确认。",
    )
    if not _contains(version.valid_from, version.valid_to, valid_from, valid_to):
        raise ValidationError("适用期间须在所选方案版本有效期内。")
    single_brand = scope_code == MemberPlan.Scope.PROJECT or (
        scope_code == MemberPlan.Scope.ROOM and version.engine_version == CONFIGURED_ENGINE_VERSION)
    if not single_brand and {"project_settlement", "project_net_settlement"} & _definitions(version.input_schema, parameter=False).keys():
        raise ValidationError("采用品牌月确认结款的方案须匹配单个品牌项目。")
    if not single_brand and "project_net_profit" in _definitions(version.input_schema, parameter=False):
        raise ValidationError("采用计提前利润的方案须匹配产生该笔利润的项目。")
    if (version.engine_version == TIER_ENGINE_VERSION and scope_code != MemberPlan.Scope.ROOM
        and _definitions(version.input_schema, parameter=False).keys() & {"personal_gsv", "session_interval_roi"}):
        raise ValidationError("采用个人 GSV 或实播区间 ROI 的方案须匹配直播间角色。")
    if version.engine_version == CONFIGURED_ENGINE_VERSION and scope_code != MemberPlan.Scope.ROOM:
        from apps.hr.services.performance_inputs import ATTRIBUTION_FIELDS

        inputs = _definitions(version.input_schema, parameter=False)
        unavailable = inputs.keys() & ATTRIBUTION_FIELDS.keys()
        if unavailable or scope_code == MemberPlan.Scope.MANAGED_PROJECTS and "target_roi" in inputs:
            raise ValidationError("所选适用范围无法提供该方案使用的个人或比例指标。")

    checked_samples = _verified_samples(version, _configuration(version), samples)

    _lock_scope(scope_code, scope_id, role_code, valid_from, valid_to)
    policy = version.role_merge_policy
    if policy and (scope_code != MemberPlan.Scope.ROOM or policy["project_room_id"] != scope_id or role_code not in policy["role_codes"]):
        raise ValidationError("方案角色汇总规则仅适用于所选品牌直播间和声明的角色。")
    bindings = _effective_bindings(scope)
    previous = None
    if supersedes_id is not None:
        if not isinstance(change_reason, str) or not change_reason.strip():
            raise ValidationError("更正方案绑定时须填写原因。")
        previous = _required(bindings.filter(pk=supersedes_id, valid_from=valid_from), "原绑定已被替代或不属同一生效起日及范围。")
        bindings = bindings.exclude(pk=previous.pk)
    if _overlapping(bindings, valid_from, valid_to).exists():
        raise ValidationError("同一范围和角色已有重叠的有效绩效方案。")

    now = timezone.now()
    if version.status_code == RecordStatus.DRAFT:
        version.status_code = RecordStatus.CONFIRMED
        version.confirmed_at = now
        version.confirmed_by_id = actor_id
        version.updated_by_id = actor_id
        version.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"])
    return MemberPlan.objects.create(
        **scope,
        valid_from=valid_from,
        valid_to=valid_to,
        revision_no=previous.revision_no + 1 if previous else 1,
        supersedes=previous,
        change_reason=change_reason,
        plan=plan,
        plan_version=version,
        trial_snapshot={
            "plan_version_id": version.pk,
            "configuration_digest": version.configuration_digest,
            "schema_version": version.schema_version,
            "engine_version": version.engine_version,
            "samples": checked_samples,
        },
        status_code=RecordStatus.CONFIRMED,
        confirmed_at=now,
        confirmed_by_id=actor_id,
        created_by_id=actor_id,
        updated_by_id=actor_id,
    )


def resolve_member_plan(*, scope_code, scope_id, role_code, on_date):
    """读取业务日期唯一的确认绑定及其实际试算版本。"""

    _period(on_date, None)
    scope = _scope_key(scope_code, scope_id, role_code)
    bindings = list(
        _effective_bindings(scope).filter(valid_from__lte=on_date)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=on_date))
        .select_related("plan_version")[:2]
    )
    if len(bindings) != 1:
        raise ValidationError("缺少唯一有效的绩效方案绑定。")
    binding = bindings[0]
    version = binding.plan_version
    snapshot = binding.trial_snapshot
    if (
        version is None
        or version.status_code != RecordStatus.CONFIRMED
        or version.plan_id != binding.plan_id
        or not isinstance(snapshot, dict)
        or not snapshot.get("samples")
        or snapshot.get("plan_version_id") != version.pk
        or snapshot.get("configuration_digest") != version.configuration_digest
        or snapshot.get("schema_version") != version.schema_version
        or snapshot.get("engine_version") != version.engine_version
        or not _contains(version.valid_from, version.valid_to, binding.valid_from, binding.valid_to)
    ):
        raise ValidationError("绑定所采用的确认版本或试算依据不完整。")
    _verified_samples(version, _configuration(version), snapshot["samples"], stored=True)
    return binding
