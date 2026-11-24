"""将项目角色表单编译为既有 HR 计算项，试算和正式确认共用同一版本规则。"""

from functools import reduce
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.hr.models import MemberPlan, PerformancePlanComponent, PerformancePlanRule
from apps.pm.models import Project

from .configured_performance import execute_components, normalize_components
from .performance import (
    MANAGEMENT_ROLES,
    RULE,
    _decimal,
    _definitions,
    _period,
    confirm_member_plan,
    create_configured_plan_version,
    create_plan,
)

TEMPLATE = "PROJECT_ROLE_PAY_V1"
ROOM_JOBS = {"HOST", "OPERATOR", "CONTENT", "CONTROL"}
METRICS = {"gsv", "settlement", "roi"}


def number(value):
    result = _decimal(value)
    if result < 0:
        raise ValidationError("金额、档位和系数须为非负数。")
    return format(result or 0, "f")


def constant(value, unit="RATIO"):
    return {"kind": "constant", "unit_code": unit, "value_type": "DECIMAL", "value": number(value)}


def call(operator, *args):
    return {"kind": "call", "operator": operator, "arguments": list(args)}


def component(code, name, expression, unit="CNY"):
    return {
        "code": code,
        "name": name,
        "unit_code": unit,
        "contribution": "ADD" if unit == "CNY" else "INFORMATION",
        "match_policy": "EXACTLY_ONE",
        "no_match_policy": "INCOMPLETE",
        "negative_policy": "INCOMPLETE",
        "rules": [
            {"code": code + "_rule", "expression": expression, "condition": RULE["condition_expression"]}
        ],
    }


def compile_scheme(role, config):
    """每份方案明选基数、边界、系数与组合；人效保留自定义入口。"""
    if not isinstance(config, dict) or role not in ROOM_JOBS | MANAGEMENT_ROLES:
        raise ValidationError("请从有效的项目管理角色或直播间角色配置方案。")
    inputs, params, components = {}, [], []
    used = {"method"}

    def field(key):
        used.add(key)
        if key not in config:
            raise ValidationError("方案配置不完整，请核对所选方式的字段。")
        return config[key]

    def metric(code):
        inputs[code] = "RATIO" if code == "target_roi" else "CNY"
        return {"kind": "input", "code": code}

    def roi(prefix):
        basis = field("roi_basis")
        if basis not in ("gsv", "gmv"):
            raise ValidationError("请选择 ROI 使用 GSV 或 GMV 除以消耗。")
        return call("DIV", metric(prefix + "_" + basis), metric(prefix + "_ad_spend"))

    def tier(key, count, selector, base, mode="WHOLE"):
        rows = field(key)
        if not isinstance(rows, list) or len(rows) != count:
            raise ValidationError(f"请完整填写 {count} 个档位。")
        bands, lowers = [], []
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or set(row) != {"from", "rate"}:
                raise ValidationError("每个档位须填写起点和费率或系数。")
            lower = number(row["from"])
            if (not index and _decimal(lower) != 0) or (index and _decimal(lower) <= _decimal(lowers[-1])):
                raise ValidationError("第一档从零起，后续起点须严格递增。")
            lowers.append(lower)
            code = key + str(index + 1)
            params.append(
                {"code": code, "value_type": "DECIMAL", "unit_code": "RATIO", "value": number(row["rate"])}
            )
            bands.append(
                {"lower": lower, "upper": None, "lower_inclusive": True, "upper_inclusive": False, "rate": code}
            )
            if index:
                bands[index - 1]["upper"] = lower
        return {"kind": "tier", "mode": mode, "selector": selector, "base": base, "bands": bands}

    method = field("method")
    if role == "HOST" and method == "HOST_TIERS":
        gsv = metric("personal_gsv")
        base, base_pay = gsv, None
        if field("with_base") is True:
            threshold = constant(field("base_gsv"), "CNY")
            base_pay = call("MUL", call("MIN", gsv, threshold), constant(field("base_rate")))
            base = call("MAX", constant("0", "CNY"), call("SUB", gsv, threshold))
        elif config["with_base"] is not False:
            raise ValidationError("请选择是否启用基础 GSV。")
        mode = field("tier_mode")
        if mode not in ("WHOLE", "PROGRESSIVE"):
            raise ValidationError("请选择全额选档或超额累进。")
        pay = tier("commission", 4, base, base, mode)
        if base_pay:
            pay = call("ADD", base_pay, pay)
        pay = tier("roi_bands", 3, roi("personal"), pay)
    elif role != "HOST" and method == "FIXED":
        pay = constant(field("amount"), "CNY")
    elif role != "HOST" and method in ("GSV", "SETTLEMENT"):
        basis = field("basis")
        allowed = {"project_settlement"} if method == "SETTLEMENT" else {"project_gsv"}
        if role in ROOM_JOBS and method == "GSV":
            allowed.add("personal_gsv")
        if not isinstance(basis, str) or basis not in allowed:
            raise ValidationError("所选指标不适用于该角色及绩效方式。")
        pay = call("MUL", metric(basis), constant(field("rate")))
    else:
        raise ValidationError("该方式尚无可发布的计薪公式。")
    if role in ("MANAGER", "OPERATOR"):
        selections = field("factors")
        if not isinstance(selections, dict) or selections.keys() - METRICS:
            raise ValidationError("考核系数仅支持 GSV、结款或 ROI 完成率。")
        factors = []
        for key, value in selections.items():
            actual = roi("project") if key == "roi" else metric("project_" + key)
            factors.append(call("MUL", call("DIV", actual, metric("target_" + key)), constant(value)))
        if factors:
            combination = field("combine")
            if combination not in ("ADD", "MUL", "MIN", "MAX"):
                raise ValidationError("请选择本方案的加权相加、连乘、最低或最高系数。")
            factor = reduce(lambda a, b: call(combination, a, b), factors)
            components.append(component("assessment", "考核系数", factor, "RATIO"))
            pay = call("MUL", pay, {"kind": "component", "code": "assessment"})
    if config.keys() != used:
        raise ValidationError("方案含有与所选方式无关的字段。")
    components.append(component("commission_pay", "角色绩效", pay))
    schema = [{"code": code, "unit_code": unit, "value_type": "DECIMAL"} for code, unit in inputs.items()]
    return {"input_schema": schema, "parameter_values": params, "components": components}


def trial_scheme(compiled, sample):
    """无写入试算；使用正式组件引擎的落分、边界和缺数处理。"""
    defs = _definitions(compiled["input_schema"], parameter=False)
    if not isinstance(sample, dict) or sample.keys() != defs.keys():
        raise ValidationError("请逐项填写方案所需的试算输入。")
    values = {code: (_decimal(number(sample[code])), unit) for code, (_, unit) in defs.items()}
    normalized = normalize_components(
        compiled["components"], compiled["input_schema"], compiled["parameter_values"]
    )
    run = execute_components(
        [
            (PerformancePlanComponent(**item), [PerformancePlanRule(**rule) for rule in rules])
            for item, rules in normalized
        ],
        values,
        _definitions(compiled["parameter_values"], parameter=True),
    )
    if run.failure:
        raise ValidationError(run.failure)
    return str(run.net)


def paid_rows():
    return (
        MemberPlan.objects.filter(trial_snapshot__template=TEMPLATE, status_code="CONFIRMED")
        .exclude(revisions__status_code="CONFIRMED")
        .select_related("plan", "plan_version", "project", "project_room__project")
    )


@transaction.atomic
def publish(member, name, start, end, config, sample, expected, actor, *, source=None):
    """项目锁内重查成员，样例与预期吻合后同时确认金额方案及适用角色。"""
    _period(start, end)
    Project.objects.select_for_update().get(pk=member.project_id)
    member.refresh_from_db()
    if (
        member.status_code != "CONFIRMED"
        or (member.valid_to and member.valid_to <= start)
        or (end and end <= member.valid_from)
    ):
        raise ValidationError("所选成员与方案生效期间没有交集。")
    role = member.role_code
    if (member.project_room_id is None) != (role in MANAGEMENT_ROLES):
        raise ValidationError("请先把人员关联到实际直播间或项目管理角色。")
    compiled = compile_scheme(role, config)
    amount = trial_scheme(compiled, sample)
    if _decimal(expected) != _decimal(amount):
        raise ValidationError("预期金额与复算不符，请核对样例。")
    scope = (
        {"project_room_id": member.project_room_id}
        if member.project_room_id
        else {"project_id": member.project_id}
    )
    existing = (
        paid_rows()
        .filter(**scope, role_code=role, valid_from=start, valid_to=end, plan__name=name, created_by_id=actor)
        .first()
    )
    if (
        existing
        and existing.trial_snapshot.get("scheme") == config
        and existing.trial_snapshot.get("sample") == sample
        and (source is None or existing.plan_version_id == source.plan_version_id)
    ):
        return existing
    if source is None:
        plan = create_plan(plan_code="pay_" + uuid4().hex[:28], name=name, actor_id=actor)
        version = create_configured_plan_version(
            plan_id=plan.pk, valid_from=start, valid_to=end, actor_id=actor, **compiled
        )
    else:
        if source.role_code != role or not source.plan.is_active:
            raise ValidationError("请选择同角色的有效计薪方案。")
        version = source.plan_version
    binding = confirm_member_plan(
        version_id=version.pk,
        scope_code="ROOM" if member.project_room_id else "PROJECT",
        scope_id=member.project_room_id or member.project_id,
        role_code=role,
        valid_from=start,
        valid_to=end,
        samples=[{"inputs": sample, "expected": expected}],
        actor_id=actor,
    )
    binding.trial_snapshot.update(template=TEMPLATE, scheme=config, sample=sample)
    binding.save(update_fields=["trial_snapshot"])
    return binding
