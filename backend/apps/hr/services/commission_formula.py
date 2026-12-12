"""将自定义表单编译为既有绩效引擎表达式。试算与正式版本共用编译结果。"""

from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError

from apps.hr.services.configured_performance import _node
from apps.hr.services.performance import PERSONAL_MONTH_ROI, RULE, WORKING_PRECISION, _code, _decimal, performance_input_decimal
from kit.money import round_money


# 目录内的正式来源代码直接对应既有绩效输入原单。其余指标仅可登记草稿、试算。
SOURCES = {
    "PERSONAL_GSV": ("本人业务月 GSV", "CNY", True),
    "PROJECT_GSV": ("项目业务月 GSV", "CNY", True),
    "PROJECT_SETTLEMENT": ("项目确认结款", "CNY", True),
    "PERSONAL_AD_SPEND": ("本人归因消耗", "CNY", True),
    "PROJECT_AD_SPEND": ("项目消耗", "CNY", True),
    "TARGET_GSV": ("项目 GSV 目标", "CNY", True),
    "TARGET_SETTLEMENT": ("项目结款目标", "CNY", True),
    "PERSONAL_SETTLEMENT": ("本人已归属结款", "CNY", True),
    "PROJECT_NET_SETTLEMENT": ("项目净结款（财务原单净额）", "CNY", True),
    "PROJECT_NET_PROFIT": ("项目计提前利润", "CNY", True),
    "REGULAR_HOURS": ("本人正常参播时长（扣除顶班）", "HOUR", True),
    "SUBSTITUTE_HOURS": ("本人已核准顶班时长（小时）", "HOUR", True),
    "PROJECT_BASE_SALARY": ("项目人员底薪合计", "CNY", True),
    "PROJECT_SALARY_MULTIPLE": ("结款 ÷ 项目人员底薪合计", "RATIO", True),
    "HOURS": ("本人实际时长（小时）", "HOUR", True),
    "ROI": ("本人月度 ROI（个人 GSV ÷ 个人消耗）", "RATIO", True),
    "RANK": ("项目角色内确认 GSV 名次", "RANK", True),
    "COMPLETION": ("完成率（比例值）", "RATIO", False),
}


def source_catalog():
    """通用模板和项目角色编辑器共用同一指标目录。"""
    return [{"code": code, "label": label, "unit": unit, "precision": source_precision(code), "available": available}
            for code, (label, unit, available) in SOURCES.items()]


def source_code(source):
    """将界面目录编号映射至正式绩效引擎的输入字段。"""
    return {"ROI": PERSONAL_MONTH_ROI, "HOURS": "personal_live_seconds", "REGULAR_HOURS": "personal_regular_seconds", "SUBSTITUTE_HOURS": "personal_substitute_seconds"}.get(source, source.lower())


def engine_value(source, number):
    """界面按小时填写。引擎以秒比较边界，并在乘完时薪后才折算成金额。"""
    return number * 3600 if source in ("HOURS", "SUBSTITUTE_HOURS", "REGULAR_HOURS") else number


def source_precision(source):
    """样例的小数位与正式归因、项目月报和结款原单一致。"""
    if source in ("ROI", "PROJECT_SALARY_MULTIPLE"):
        return 64
    if source == "RANK":
        return 0
    if source.endswith(("_GSV", "_AD_SPEND")):
        return 6
    if source.endswith(("_SETTLEMENT", "_PROFIT")):
        return 2
    return 8


def equal_share_amount(total, count, ordinal):
    """按整分均分，任用编号由小至大承担尾差，序号从零起算。"""
    if count <= 0 or not 0 <= ordinal < count:
        raise ValidationError("分配名单或人员顺序无效。")
    cents, remainder = divmod(int(total * 100), count)
    return Decimal(cents + (ordinal < remainder)).scaleb(-2)


def eligible_recipients(distribution, recipients, *, require_rank=False):
    """核对并筛选示例人员，保留同名次的所有资格、对应名次及权重。"""
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= 200:
        raise ValidationError("试算名单须有一至两百人。")
    eligible = {}
    seen = set()
    for row in recipients:
        if not isinstance(row, dict) or set(row) - {"id", "rank", "weight"}:
            raise ValidationError("分配试算行无效。")
        person = row.get("id")
        if type(person) is not int or person <= 0 or person in seen:
            raise ValidationError("试算人员编号应为唯一正整数。")
        seen.add(person)
        rank = row.get("rank")
        if rank is not None and (type(rank) is not int or rank < 1):
            raise ValidationError("试算名次应为正整数。")
        if require_rank and rank is None:
            raise ValidationError("按个人名次选档时，每位样例人员均须填报名次。")
        if distribution.get("rank") is not None:
            if rank is None:
                raise ValidationError("名单缺少用于筛选的名次。")
        weight = _decimal(row.get("weight")) if distribution["mode"] == "WEIGHTED" else Decimal(1)
        if weight < 0:
            raise ValidationError("权重须为非负数。")
        eligible[person] = (rank, weight)
    cutoff=distribution.get("rank")
    if cutoff is not None:
        from collections import Counter
        counts=Counter(rank for rank,_ in eligible.values())
        eligible={p:(rank,w) for p,(rank,w) in eligible.items() if rank<=cutoff<rank+counts[rank]}
    if not eligible or not any(weight for _, weight in eligible.values()):
        raise ValidationError("没有符合资格且有有效权重的人员。")
    return eligible


def trial_shares(amount, distribution, eligible):
    """按已验证的示例资格分配金额，各共享分额合计须等于池额。"""
    weights = {person: weight for person, (_, weight) in eligible.items()}
    people = sorted(weights)
    if distribution["mode"] == "INDEPENDENT":
        amounts = [amount] * len(people)
    elif distribution["mode"] == "EQUAL":
        amounts = [equal_share_amount(amount, len(people), i) for i in range(len(people))]
    else:
        # 权重最多八位小数，转整数后精确计算最大余数，以稳定编号破同分。
        units = [int(weights[p].scaleb(8)) for p in people]
        cents = int(amount * 100)
        total_weight = sum(units)
        quotients = [divmod(cents * weight, total_weight) for weight in units]
        shares = [quotient for quotient, _ in quotients]
        order = sorted(range(len(people)), key=lambda i: (-quotients[i][1], people[i]))
        for i in order[:cents - sum(shares)]:
            shares[i] += 1
        amounts = [Decimal(value).scaleb(-2) for value in shares]
    return {"total": format(sum(amounts), ".2f"), "recipient_count": len(people),
            "shares": [{"id": pk, "amount": format(value, ".2f")} for pk, value in zip(people, amounts, strict=True)]}


def decimal_text(value, *, nonnegative=False):
    """保留业务输入精度，只在生成最终提成金额时落分。"""
    number = _decimal(value)
    if nonnegative and number < 0:
        raise ValidationError("输入应当为非负数。")
    return format(number, "f")


def constant(value, unit):
    return {"kind": "constant", "value_type": "DECIMAL", "unit_code": unit, "value": value}


def call(operator, left, right):
    return {"kind": "call", "operator": operator, "arguments": [left, right]}


class CommissionFormula:
    """保留编辑别名与已确认来源的映射，发布时校验每个来源已接入。"""

    def __init__(self, config, *, publish=False):
        if not isinstance(config, dict) or config.keys() - {"inputs", "calculation", "distribution", "editor_state", "gsv_gate"}:
            raise ValidationError("自定义方案结构无效。")
        inputs = config.get("inputs")
        if not isinstance(inputs, list) or len(inputs) > 16:
            raise ValidationError("请选择有效的有限输入集合。")
        self.inputs = {}
        self.units = {}
        limits = []
        for item in inputs:
            if not isinstance(item, dict) or not {"key", "source"}.issubset(item) or item.keys() - {"key", "source", "minimum"}:
                raise ValidationError("输入须包含变量名和数据来源。")
            key, source = _code(item["key"]), item["source"]
            if not isinstance(source, str) or source not in SOURCES or key in self.inputs or source in self.inputs.values():
                raise ValidationError("输入变量和来源须有效且唯一。")
            if publish and not SOURCES[source][2]:
                raise ValidationError(f"{SOURCES[source][0]}仍缺正式来源。")
            self.inputs[key] = source
            # 小时和名次以维度约束限于对应表单节点，再编译为引擎无量纲数。
            self.units[source_code(source)] = "CNY" if SOURCES[source][1] == "CNY" else "RATIO"
            if item.get("minimum") not in (None, ""):
                key_code = source_code(source)
                threshold = decimal_text(item["minimum"], nonnegative=True)
                threshold = format(engine_value(source, Decimal(threshold)), "f")
                limits.append({"kind": "compare", "operator": "GTE", "left": {"kind": "input", "code": key_code},
                               "right": constant(threshold, self.units[key_code])})
        if publish and "PROJECT_SALARY_MULTIPLE" in self.inputs.values() and "PROJECT_SETTLEMENT" not in self.inputs.values():
            raise ValidationError("结款底薪倍数须同时选取项目确认结款，留存同笔结算原单。")
        distribution = config.get("distribution")
        if not isinstance(distribution, dict) or set(distribution) - {"mode", "rank"} or distribution.get("mode") not in (
            "INDEPENDENT", "EQUAL", "WEIGHTED"
        ):
            raise ValidationError("请明确独立计提或共享池的分配方式。")
        if distribution.get("rank") is not None:
            if type(distribution["rank"]) is not int or distribution["rank"] < 1:
                raise ValidationError("参与资格名次须为正整数。")
        if publish and distribution["mode"] == "EQUAL" and not self.inputs:
            raise ValidationError("正式共享池至少需要一个可核对的项目来源。")
        if distribution["mode"] != "INDEPENDENT" and any(
            source.startswith("PERSONAL_") or source in ("HOURS", "SUBSTITUTE_HOURS", "REGULAR_HOURS", "ROI", "RANK", "COMPLETION")
            for source in self.inputs.values()
        ):
            raise ValidationError("共享池须使用同一项目范围内的公共来源。")
        self.parameters = {}
        self.node_count = 0
        expr = config.get("calculation")
        self.rules = self._rules(expr)
        if "gsv_gate" in config:
            # 明确的领取门槛未达时计零。沿用旧方案的适用域语义，缺少原始数据仍须复核。
            gate = config["gsv_gate"]
            if (not isinstance(gate, dict) or set(gate) != {"operator", "amount"}
                    or gate["operator"] not in ("GT", "GTE") or "PERSONAL_GSV" not in self.inputs.values()):
                raise ValidationError("个人 GSV 门槛需要本人业务月 GSV、比较方式及金额。")
            threshold = decimal_text(gate["amount"], nonnegative=True)
            if Decimal(threshold).as_tuple().exponent < -2 or Decimal(threshold) >= 10**14:
                raise ValidationError("门槛金额最多 14 位整数、2 位小数。")
            below = {"kind": "compare", "operator": "LTE" if gate["operator"] == "GT" else "LT",
                     "left": {"kind": "input", "code": "personal_gsv"}, "right": constant(threshold, "CNY")}
            self.rules.insert(0, {"code": "below_gsv_gate", "condition": below, "expression": constant("0", "CNY")})
        # 适用域同时编进正式计算条件。业务预期外的原数会进入未命中待核对状态。
        for rule in self.rules:
            for limit in limits:
                rule["condition"] = {"kind": "logic", "operator": "AND", "arguments": [limit, rule["condition"]]}
        refs = self.references(dict.fromkeys(self.units))
        for rule in self.rules:
            if _node(rule["condition"], refs, checking=True)[1] != "BOOLEAN" or _node(
                rule["expression"], refs, checking=True
            )[1] != "CNY":
                raise ValidationError("每条分支须输出金额。")

    def _input(self, key, *, units=None):
        if not isinstance(key, str) or key not in self.inputs:
            raise ValidationError("公式引用的变量尚未声明。")
        source = self.inputs[key]
        if units and SOURCES[source][1] not in units:
            raise ValidationError("所选指标的单位与公式不符。")
        return {"kind": "input", "code": source_code(source)}

    def _percent(self, value):
        value = _decimal(value)
        if not 0 <= value <= 100:
            raise ValidationError("比例须在 0 到 100 之间。")
        return format(value / 100, "f")

    def _branches(self, expr):
        key = expr.get("input")
        selector = self._input(key)
        unit = self.units[selector["code"]]
        branches = expr.get("branches")
        if not isinstance(branches, list) or not 2 <= len(branches) <= 8:
            raise ValidationError("选档须有二至八个连续分支。")
        last = None
        conditions = []
        for pos, branch in enumerate(branches):
            if not isinstance(branch, dict) or set(branch) - {"upper", "inclusive", "calculation"} or "upper" not in branch:
                raise ValidationError("档位须有上界和计算方式。")
            if pos == len(branches) - 1:
                if branch["upper"] is not None:
                    raise ValidationError("最后一档须覆盖剩余范围。")
                cond = RULE["condition_expression"]
            else:
                upper = _decimal(branch["upper"])
                if type(branch.get("inclusive")) is not bool or (last is not None and upper <= last):
                    raise ValidationError("档位须按上界递增并明确边界归属。")
                cond = {"kind": "compare", "operator": "LTE" if branch["inclusive"] else "LT",
                        "left": selector, "right": constant(format(engine_value(self.inputs[key], upper), "f"), unit)}
                last = upper
            conditions.append((cond, branch.get("calculation")))
        return conditions

    def _rules(self, expr):
        if isinstance(expr, dict) and expr.get("type") == "CONDITIONAL":
            self._shape(expr, "input", "branches")
            return [{"code": f"band{i}", "condition": cond, "expression": self._expression(branch, 1)}
                    for i, (cond, branch) in enumerate(self._branches(expr), 1)]
        return [{"code": "commission", "condition": RULE["condition_expression"], "expression": self._expression(expr, 1)}]

    @staticmethod
    def _shape(expr, *fields):
        if set(expr) != {"type", *fields}:
            raise ValidationError("公式的操作数或单位字段有误。")

    def _expression(self, expr, depth):
        self.node_count += 1
        if depth > 8 or self.node_count > 64 or not isinstance(expr, dict):
            raise ValidationError("公式为空或超过允许的复杂度。")
        kind = expr.get("type")
        if kind == "FIXED":
            self._shape(expr, "amount")
            return constant(decimal_text(expr["amount"], nonnegative=True), "CNY")
        if kind == "INPUT":
            self._shape(expr, "input")
            return self._input(expr["input"], units=("CNY", "RATIO"))
        if kind == "RATIO":
            self._shape(expr, "percent")
            return constant(self._percent(expr["percent"]), "RATIO")
        if kind == "PERCENT_OF":
            self._shape(expr, "input", "percent")
            return call("MUL", self._input(expr["input"], units=("CNY",)), constant(self._percent(expr["percent"]), "RATIO"))
        if kind == "HOURLY":
            self._shape(expr, "input", "hourly_rate")
            seconds = self._input(expr["input"], units=("HOUR",))
            rate = constant(decimal_text(expr["hourly_rate"], nonnegative=True), "CNY")
            return call("DIV", call("MUL", seconds, rate), constant("3600", "RATIO"))
        if kind in ("ADD", "SUB", "MUL", "DIV"):
            self._shape(expr, "left", "right")
            return call(kind, self._expression(expr["left"], depth + 1), self._expression(expr["right"], depth + 1))
        if kind == "PROGRESSIVE":
            self._shape(expr, "input", "bands")
            selector = self._input(expr["input"], units=("CNY",))
            items = expr["bands"]
            if not isinstance(items, list) or not 1 <= len(items) <= 8:
                raise ValidationError("累进公式支持一至八档。")
            bands, lower = [], "0"
            for index, item in enumerate(items):
                if not isinstance(item, dict) or set(item) != {"upper", "percent"}:
                    raise ValidationError("累进段须指定上界与百分数。")
                upper = item["upper"]
                if (upper is None) != (index == len(items) - 1):
                    raise ValidationError("最后一个累进段须覆盖所有剩余金额。")
                rate = f"rate{len(self.parameters) + 1}"
                self.parameters[rate] = self._percent(item["percent"])
                upper = decimal_text(upper) if upper is not None else None
                bands.append({"lower": lower, "upper": upper, "lower_inclusive": True, "upper_inclusive": False, "rate": rate})
                lower = upper
            return {"kind": "tier", "mode": "PROGRESSIVE", "selector": selector, "base": selector, "bands": bands}
        if kind == "CONDITIONAL":
            self._shape(expr, "input", "branches")
            conditions = self._branches(expr)
            result = self._expression(conditions[-1][1], depth + 1)
            for cond, branch in reversed(conditions[:-1]):
                result = {"kind": "call", "operator": "IF", "arguments": [cond, self._expression(branch, depth + 1), result]}
            return result
        raise ValidationError("请选择支持的提成公式。")

    def references(self, values):
        return {"input": {key: (values[key], unit) for key, unit in self.units.items()},
                "parameter": {key: (_decimal(value), "RATIO") for key, value in self.parameters.items()},
                "component": {}}

    def version_fields(self):
        """生成正式引擎要求的具名变量、参数和互斥选档计算项。"""
        return {"input_schema": [{"code": key, "value_type": "DECIMAL", "unit_code": unit} for key, unit in self.units.items()],
                "parameter_values": [{"code": key, "value_type": "DECIMAL", "unit_code": "RATIO", "value": value}
                                     for key, value in self.parameters.items()],
                "components": [{"code": "commission", "name": "提成", "match_policy": "FIRST_MATCH",
                                "no_match_policy": "INCOMPLETE", "contribution": "ADD", "unit_code": "CNY",
                                "negative_policy": "INCOMPLETE", "rules": self.rules}]}

    def sample_values(self, sample):
        if not isinstance(sample, dict) or set(sample) != set(self.inputs):
            raise ValidationError("请为每一项来源提供试算数值。")
        values = {}
        for alias, source in self.inputs.items():
            number = performance_input_decimal(source_code(source), sample[alias])
            if number.as_tuple().exponent < -source_precision(source):
                raise ValidationError("输入小数位超出该来源的精度。")
            if number < 0 or (source == "RANK" and (number < 1 or number != number.to_integral_value())):
                raise ValidationError("业绩来源值或名次无效。")
            values[source_code(source)] = format(engine_value(source, number), "f")
        return values

    def trial(self, sample):
        values = {code: performance_input_decimal(code, value) for code, value in self.sample_values(sample).items()}
        refs = self.references(values)
        with localcontext() as context:
            context.prec = WORKING_PRECISION
            for rule in self.rules:
                if _node(rule["condition"], refs)[0]:
                    trace = []
                    amount, _ = _node(rule["expression"], refs, trace=trace)
                    if amount is None or amount < 0 or amount >= 10**16:
                        raise ValidationError("提成金额异常，请核对条件和来源。")
                    rounded = round_money(amount)
                    if rounded >= 10**16:
                        raise ValidationError("提成落分后超出金额范围。")
                    bands = [band for entry in trace if entry["kind"] == "tier" for band in entry["bands"]]
                    return {"amount": format(rounded, ".2f"),
                            "details": [{"code": "commission", "amount": format(rounded, ".2f"),
                                         "rule": rule["code"], "bands": bands}]}
        raise ValidationError("没有命中可用的规则。")
