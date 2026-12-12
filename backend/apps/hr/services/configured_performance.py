"""校验和执行多计算项绩效规则，独立于业务取数与持久化。"""

from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext
from operator import eq, ge, gt, le, lt, ne

from django.core.exceptions import ValidationError

from apps.hr.models import PerformancePlanComponent
from apps.hr.services.performance import (
    MAX_AMOUNT, MAX_DEPTH, PERSONAL_MONTH_ROI, ROUNDING_POLICY, UNITS, WORKING_PRECISION,
    NoMatchingTier, UndefinedCompletionRate, _code, _decimal, _definitions, _evaluate_completion, _evaluate_tier,
)
from kit.money import ZERO, add, div, mul, round_money, sub


MAX_COMPONENTS = 8
MAX_RULES = 8
MAX_TOTAL_RULES = 32
MAX_NODES = 128
COMPONENT_FIELDS = (
    "component_code", "name", "evaluation_order", "match_policy_code", "no_match_policy_code", "aggregation_code",
    "output_kind_code", "unit_code", "contribution_code", "rounding_policy_code", "negative_result_policy_code", "is_enabled",
)
RULE_FIELDS = ("line_no", "rule_code", "priority", "is_enabled", "condition_expression", "calculation_expression")
COMPARISONS = {"LT": lt, "LTE": le, "GT": gt, "GTE": ge, "EQ": eq, "NE": ne}
CALL_ARITIES = {"ADD": 2, "SUB": 2, "MUL": 2, "DIV": 2, "MIN": 2, "MAX": 2, "ABS": 1, "IF": 3}
BOOLEAN = "BOOLEAN"
CNY = "CNY"
RATIO = "RATIO"


class UnresolvedRule(ValidationError):
    """业务数值或匹配项尚未形成。"""


@dataclass(frozen=True, slots=True)
class ComponentRun:
    component: PerformancePlanComponent
    status: str
    snapshot: dict
    failure: str | None = None


@dataclass(frozen=True, slots=True)
class PlanRun:
    components: tuple[ComponentRun, ...]
    gross: Decimal | None
    deduction: Decimal | None
    net: Decimal | None
    failure: str | None


def _choice(value, options, message):
    if not isinstance(value, str) or value not in options:
        raise ValidationError(message)
    return value


def _shape(node, fields):
    if set(node) != {"kind", *fields}:
        raise ValidationError("条件或算式节点字段不完整。")


def _node(expression, references, *, checking=False, trace=None):
    """先完整校验结构与类型，执行时只计算业务实际采用的分支。"""
    remaining = MAX_NODES

    def evaluate(node, depth=1):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > MAX_DEPTH or not isinstance(node, dict):
            raise ValidationError("条件或算式超过节点数及嵌套限制。")
        kind = node.get("kind")
        if kind in ("input", "parameter", "component"):
            _shape(node, ("code",))
            code = _code(node["code"])
            if code not in references[kind]:
                raise ValidationError("条件或算式引用了未声明的变量或未执行的计算项。")
            value, unit = references[kind][code]
            return (None if checking else value), unit
        if kind == "constant":
            _shape(node, ("value_type", "unit_code", "value"))
            value, unit = node["value"], node["unit_code"]
            if node["value_type"] == BOOLEAN and unit == BOOLEAN and type(value) is bool:
                return (None if checking else value), unit
            if node["value_type"] != "DECIMAL" or not isinstance(unit, str) or unit not in UNITS:
                raise ValidationError("常量须使用受支持的类型和单位。")
            value = _decimal(value)
            return (None if checking else value), unit
        if kind == "compare":
            _shape(node, ("operator", "left", "right"))
            operator = _choice(node["operator"], COMPARISONS, "比较操作符不受支持。")
            left, left_unit = evaluate(node["left"], depth + 1)
            right, right_unit = evaluate(node["right"], depth + 1)
            if left_unit != right_unit or (left_unit == BOOLEAN and operator not in ("EQ", "NE")):
                raise ValidationError("比较两侧须同类型和单位，布尔值只可比较相等。")
            return (None if left is None or right is None else COMPARISONS[operator](left, right)), BOOLEAN
        if kind == "logic":
            _shape(node, ("operator", "arguments"))
            operator = _choice(node["operator"], ("AND", "OR", "NOT"), "逻辑操作符不受支持。")
            arguments = node["arguments"]
            if not isinstance(arguments, list) or not (len(arguments) == 1 if operator == "NOT" else 2 <= len(arguments) <= 8):
                raise ValidationError("NOT 须有一个条件，AND/OR 须有两至八个条件。")
            values = []
            for argument in arguments:
                value, unit = evaluate(argument, depth + 1)
                if unit != BOOLEAN:
                    raise ValidationError("逻辑组合只接受布尔条件。")
                if not checking and (operator == "AND" and value is False or operator == "OR" and value is True):
                    return value, BOOLEAN
                values.append(value)
            if None in values:
                return None, BOOLEAN
            return (not values[0] if operator == "NOT" else operator == "AND"), BOOLEAN
        if kind == "tier":
            return _evaluate_tier(node, references, depth, trace, evaluate=evaluate)
        if kind == "completion":
            completion_references = references
            if checking:
                completion_references = {**references, "input": {code: (None, unit) for code, (_, unit) in references["input"].items()}}
            return _evaluate_completion(node, completion_references, trace)
        if kind != "call":
            raise ValidationError("条件或算式含不受支持的节点。")
        _shape(node, ("operator", "arguments"))
        operator = _choice(node["operator"], CALL_ARITIES, "算式操作符不受支持。")
        arguments = node["arguments"]
        if not isinstance(arguments, list) or len(arguments) != CALL_ARITIES[operator]:
            raise ValidationError("算式参数数量不正确。")
        if operator == "IF":
            condition, unit = evaluate(arguments[0], depth + 1)
            if unit != BOOLEAN:
                raise ValidationError("IF 的首个参数须为布尔条件。")
            if checking:
                _, left_unit = evaluate(arguments[1], depth + 1)
                _, right_unit = evaluate(arguments[2], depth + 1)
                if left_unit != right_unit:
                    raise ValidationError("IF 的两个结果分支须同类型和单位。")
                return None, left_unit
            if condition is None:
                raise UnresolvedRule("IF 条件的输入尚未形成。")
            return evaluate(arguments[1 if condition else 2], depth + 1)
        values = [evaluate(argument, depth + 1) for argument in arguments]
        return _numeric(operator, values)

    return evaluate(expression)


def _numeric(operator, values):
    left, left_unit = values[0]
    right, right_unit = values[-1]
    if BOOLEAN in (left_unit, right_unit):
        raise ValidationError("数值算式不能使用布尔值。")
    if operator == "MUL":
        if RATIO not in (left_unit, right_unit):
            raise ValidationError("乘法须至少包含一个无量纲比例。")
        unit = right_unit if left_unit == RATIO else left_unit
    elif operator == "DIV":
        if right_unit != RATIO and left_unit != right_unit:
            raise ValidationError("除法须使用同单位，或以无量纲比例为分母。")
        unit = RATIO if left_unit == right_unit else left_unit
    else:
        if left_unit != right_unit:
            raise ValidationError("同一算式的参数单位不一致。")
        unit = left_unit
    if left is None or right is None:
        return None, unit
    if operator == "DIV" and right == 0:
        raise UnresolvedRule("算式分母为零，需核对条件或已确认来源。")
    operations = {"ADD": add, "SUB": sub, "MUL": mul, "DIV": lambda value, divisor: div(value, divisor, quantize=False),
                  "MIN": min, "MAX": max, "ABS": lambda value, _: abs(value)}
    return operations[operator](left, right), unit


def normalize_components(components, input_schema, parameter_values):
    """把公开配置校验为可写入既有计算项和规则表的值。"""
    from apps.hr.services.performance_inputs import ATTRIBUTION_FIELDS, PROJECT_METRIC_FIELDS, PROJECT_TARGET_FIELDS

    inputs = _definitions(input_schema, parameter=False)
    parameters = _definitions(parameter_values, parameter=True)
    # 个人月 ROI 是本人月内已确认归因汇总之比，有别于单段 ROI。
    supported = ATTRIBUTION_FIELDS | PROJECT_METRIC_FIELDS | PROJECT_TARGET_FIELDS | {
        "project_net_profit": (None, "CNY"), "project_net_settlement": (None, "CNY"),
        "personal_regular_seconds": (None, "RATIO"),
        "personal_substitute_seconds": (None, "RATIO"), "project_base_salary": (None, "CNY"),
        "project_salary_multiple": (None, "RATIO"),
        "project_settlement": (None, "CNY"), PERSONAL_MONTH_ROI: (None, "RATIO"), "personal_live_seconds": (None, "RATIO"),
        "personal_settlement": (None, "CNY"), "rank": (None, "RATIO"),
    }
    if any(code not in supported or unit != supported[code][1] for code, (_, unit) in inputs.items()):
        raise ValidationError("输入须引用已支持的绩效取数指标和单位。")
    if not isinstance(components, list) or not 1 <= len(components) <= MAX_COMPONENTS:
        raise ValidationError("请配置一至八个计算项。")
    component_keys = {"code", "name", "match_policy", "no_match_policy", "contribution", "unit_code", "negative_policy", "rules"}
    references = {"input": inputs, "parameter": parameters, "component": {}}
    normalized, rule_codes = [], set()
    line_no = 0
    for order, item in enumerate(components, start=1):
        if not isinstance(item, dict) or set(item) != component_keys:
            raise ValidationError("计算项须明确配置命中、结果及规则。")
        code, name = _code(item["code"]), item["name"]
        if code in references["component"] or not isinstance(name, str) or not 1 <= len(name.strip()) <= 128:
            raise ValidationError("计算项编码须唯一，名称须为一至 128 个字符。")
        unit = _choice(item["unit_code"], UNITS, "计算项单位须为金额或比例。")
        contribution = _choice(item["contribution"], PerformancePlanComponent.Contribution.values, "请选择计算项的汇总用途。")
        negative = _choice(item["negative_policy"], PerformancePlanComponent.NegativeResultPolicy.values, "请选择负值处理方式。")
        if (unit != CNY and contribution != "INFORMATION") or (contribution == "DEDUCT" and negative == "ALLOW"):
            raise ValidationError("比例项仅供参考，扣减项须使用非负金额。")
        match = _choice(item["match_policy"], PerformancePlanComponent.MatchPolicy.values, "请选择规则命中方式。")
        no_match = _choice(item["no_match_policy"], PerformancePlanComponent.NoMatchPolicy.values, "请选择未命中处理方式。")
        rules = item["rules"]
        if not isinstance(rules, list) or not 1 <= len(rules) <= MAX_RULES or line_no + len(rules) > MAX_TOTAL_RULES:
            raise ValidationError("每项配置一至八条规则，整份方案最多 32 条。")
        normalized_rules = []
        for priority, rule in enumerate(rules, start=1):
            if not isinstance(rule, dict) or set(rule) != {"code", "condition", "expression"}:
                raise ValidationError("规则须提供编码、条件及算式。")
            rule_code = _code(rule["code"])
            if rule_code in rule_codes:
                raise ValidationError("方案内的规则编码须唯一。")
            if _node(rule["condition"], references, checking=True)[1] != BOOLEAN:
                raise ValidationError("规则条件须输出布尔值。")
            if _node(rule["expression"], references, checking=True)[1] != unit:
                raise ValidationError("规则算式的输出类型及单位须与计算项一致。")
            line_no += 1
            rule_codes.add(rule_code)
            normalized_rules.append({
                "line_no": line_no, "rule_code": rule_code, "priority": priority, "is_enabled": True,
                "condition_expression": rule["condition"], "calculation_expression": rule["expression"],
            })
        references["component"][code] = (None, unit)
        normalized.append(({
            "component_code": code, "name": name.strip(), "evaluation_order": order,
            "match_policy_code": match, "no_match_policy_code": no_match,
            "aggregation_code": "SUM" if match == "ALL_MATCH" else "SELECT_ONE",
            "output_kind_code": "MONEY" if unit == CNY else "RATIO", "unit_code": unit,
            "contribution_code": contribution, "rounding_policy_code": ROUNDING_POLICY if unit == CNY else None,
            "negative_result_policy_code": negative, "is_enabled": True,
        }, normalized_rules))
    if not any(component["contribution_code"] != "INFORMATION" for component, _ in normalized):
        raise ValidationError("方案须明确至少一个计入绩效的金额项。")
    return normalized


def _format(value):
    return None if value is None else format(value, "f")


def _numeric_snapshot(values):
    return {code: {"value": _format(value), "unit_code": unit} for code, (value, unit) in values.items()}


def _run_component(component, rules, references):
    trace = []
    rule_evaluations = [
        {"rule_id": rule.pk, "rule_code": rule.rule_code, "matched": None, "selected": False, "raw_value": None} for rule in rules
    ]
    snapshot = {
        "component_code": component.component_code, "component_name": component.name,
        "unit_code": component.unit_code, "contribution_code": component.contribution_code,
        "input_values_snapshot": _numeric_snapshot(references["input"]),
        "parameter_snapshot": _numeric_snapshot(references["parameter"]),
        "prior_components_snapshot": _numeric_snapshot(references["component"]),
        "rule_evaluation_snapshot": rule_evaluations, "rounding_policy_code": component.rounding_policy_code,
        "match_policy_code": component.match_policy_code, "no_match_policy_code": component.no_match_policy_code,
        "negative_result_policy_code": component.negative_result_policy_code, "explicit_no_match_zero": False,
        "unrounded_value": None, "result_value": None, "amount": None,
    }
    selected = []
    try:
        for rule, evaluation in zip(rules, rule_evaluations, strict=True):
            matched, _ = _node(rule.condition_expression, references, trace=trace)
            evaluation["matched"] = matched
            if matched is None:
                raise UnresolvedRule("规则条件引用的输入或前置计算项尚未形成。")
            if matched:
                selected.append((rule, evaluation))
                if component.match_policy_code == "FIRST_MATCH":
                    break
        if not selected and component.no_match_policy_code != "ZERO":
            failure = "没有匹配规则。"
            status = "ERROR" if component.no_match_policy_code == "ERROR" else "INCOMPLETE"
            return ComponentRun(component, status, snapshot, failure)
        if len(selected) > 1 and component.match_policy_code == "EXACTLY_ONE":
            return ComponentRun(component, "ERROR", snapshot, "规则要求恰好匹配一条，但存在多条命中。")
        values = []
        for rule, evaluation in selected:
            evaluation["selected"] = True
            value, _ = _node(rule.calculation_expression, references, trace=trace)
            evaluation["raw_value"] = _format(value)
            if value is None:
                raise UnresolvedRule("命中规则的算式缺少输入或前置结果。")
            values.append(value)
        raw = add(*values)
        snapshot["explicit_no_match_zero"] = not selected
        snapshot["unrounded_value"] = _format(raw)
        if raw < 0 and component.negative_result_policy_code != "ALLOW":
            status = "ERROR" if component.negative_result_policy_code == "ERROR" else "INCOMPLETE"
            return ComponentRun(component, status, snapshot, "计算项为负值，需核对方案。")
        value = round_money(raw) if component.unit_code == CNY else raw
        if value.copy_abs() >= MAX_AMOUNT:
            return ComponentRun(component, "ERROR", snapshot, "计算项结果超出支持范围。")
        snapshot["amount" if component.unit_code == CNY else "result_value"] = _format(value)
        return ComponentRun(component, "CALCULATED", snapshot)
    except (UnresolvedRule, NoMatchingTier, UndefinedCompletionRate) as exc:
        return ComponentRun(component, "INCOMPLETE", snapshot, exc.messages[0])
    except (ValidationError, DecimalException):
        return ComponentRun(component, "ERROR", snapshot, "计算项无法按确认配置执行。")
    finally:
        for kind in ("tier", "completion"):
            evaluations = [entry for entry in trace if entry["kind"] == kind]
            if evaluations:
                snapshot[f"{kind}_evaluation_snapshot"] = evaluations


def execute_components(configured, values, parameters):
    """依序计算并冻结各项，父结果只汇总所有完整的落分明细。"""
    references = {"input": values, "parameter": parameters, "component": {}}
    runs, gross, deduction = [], ZERO, ZERO
    with localcontext() as context:
        context.prec = WORKING_PRECISION
        for component, rules in configured:
            run = _run_component(component, rules, references)
            runs.append(run)
            result = run.snapshot["amount" if component.unit_code == CNY else "result_value"]
            value = Decimal(result) if result is not None else None
            references["component"][component.component_code] = (value, component.unit_code)
            if value is not None and component.contribution_code == "ADD":
                gross = add(gross, value)
            elif value is not None and component.contribution_code == "DEDUCT":
                deduction = add(deduction, value)
        failure = next((f"{run.component.name}：{run.failure}" for run in runs if run.failure), None)
        net = sub(gross, deduction)
        if failure is None and any(value.copy_abs() >= MAX_AMOUNT for value in (gross, deduction, net)):
            failure = "绩效汇总金额超出支持范围。"
    return PlanRun(tuple(runs), None if failure else gross, None if failure else deduction, None if failure else net, failure)
