"""专项绩效的参数和示例试算；经办人核实实际事实、个人归属后才能另行确认。"""
from decimal import Decimal, localcontext
import re

from django.core.exceptions import ValidationError
from django.utils import timezone
from kit.money import round_money
from apps.rbac.services.policy import PolicyDenied
from apps.hr.special_event_models import SpecialRewardTemplate
from apps.hr.special_event_models import RECRUITMENT_MILESTONES, SpecialEventType as Kind


def archive_template(*, template_id, revision, actor_id):
    """锁定最新版本，整组移出可选列表，保留各版原始内容。"""
    row = SpecialRewardTemplate.objects.select_for_update().filter(pk=template_id, archived_at__isnull=True).first()
    if row is None:
        raise PolicyDenied()
    versions = SpecialRewardTemplate.objects.filter(series=row.series)
    if not versions.filter(previous__isnull=True, created_by_id=actor_id).exists():
        raise PolicyDenied("scope")
    if row.revision_no != revision or hasattr(row, "successor"):
        raise ValidationError("该版本已更新，请重新读取。")
    now = timezone.now()
    versions.update(archived_at=now, updated_at=now, updated_by_id=actor_id)
    return row


def field(key, label, default, unit="元", options=()):
    return {"key": key, "label": label, "default": str(default), "unit": unit, "options": dict(options)}


GRADES = (("staff", "一般职员"), ("supervisor", "主管"), ("executive", "高级管理"))
MILESTONES = [
    field(f"{grade}_{days}", f"{label} · {days} 天", amount)
    for (grade, label), amounts in zip(GRADES, ((100, 200, 200), (200, 300, 300), (500, 500, 1000)), strict=True)
    for days, amount in zip(RECRUITMENT_MILESTONES, amounts, strict=True)
]


def amount_range(low, high):
    return [field("minimum", "最低金额", low), field("maximum", "最高金额", high)]


def custom_metric():
    return ([field("method", "计算方式", "fixed", options=(("fixed", "固定金额"), ("rate", "按业绩金额乘比例"))),
             field("fixed", "约定固定金额", 1000), field("rate", "业绩比例", 1, "%")],
            [field("base", "已核对的业绩金额", 100000)])


def catalog():
    data = {
        Kind.RECRUITMENT_MILESTONE: ("招聘里程碑",
            [field("payout", "阶段计提方式", "stage", options=(("stage", "本阶段新增"), ("cumulative", "累计达标金额减已发"))), *MILESTONES],
            [field("grade", "被招聘人岗级", "staff", options=GRADES),
             field("days", "本次达标天数", "60", options=[(str(n), f"{n} 天") for n in RECRUITMENT_MILESTONES]),
             field("paid", "此前已发金额（累计方式采用）", 100)]),
        Kind.RECRUITMENT_OPTIMIZATION: ("招聘优化奖励", amount_range(200, 1000),
            [field("compensation", "赔偿金额", 0), field("amount", "核准单人金额", 500), field("people", "符合条件人数", 1, "人")]),
        Kind.FINANCE_REWARD: ("财务奖励池", [field("pool", "奖励池比例", 10, "%"), field("manager", "经理分配比例", 85, "%")],
            [field("received", "政策奖励到账", 10000), field("expense", "项目支出", 2000)]),
        Kind.DESIGN_FIXED: ("设计固定绩效", amount_range(1000, 1500), [field("amount", "本次核准金额", 1200)]),
        Kind.PRIVATE_DOMAIN: ("私域绩效", *custom_metric()),
        Kind.TALENT: ("达播绩效", *custom_metric()),
        Kind.MANUAL: ("人工专项奖扣", [field("direction", "奖扣方向", "reward", options=(("reward", "奖励"), ("deduct", "扣减")))],
            [field("amount", "本次登记金额", 200)]),
    }
    return {str(code): {"code": str(code), "name": name, "terms": terms, "samples": samples}
            for code, (name, terms, samples) in data.items()}


def normalize(specs, data, inactive=()):
    keys = {s["key"] for s in specs}
    if not isinstance(data, dict) or set(data) - keys or keys - set(data) - set(inactive):
        raise ValidationError("请按所选专项类型填写全部参数。")
    values = {}
    for spec in specs:
        key, label, unit = spec["key"], spec["label"], spec["unit"]
        value = spec["default"] if key in inactive else data[key]
        if not isinstance(value, str):
            raise ValidationError(f"请核对{label}。")
        if spec["options"]:
            if value not in spec["options"]:
                raise ValidationError(f"请选择有效的{label}。")
        else:
            precision = 4 if unit == "%" else 2
            pattern = r"[0-9]{1,6}" if unit == "人" else rf"[0-9]{{1,16}}(?:\.[0-9]{{1,{precision}}})?"
            if not re.fullmatch(pattern, value) or (unit == "%" and Decimal(value) > 100):
                raise ValidationError(f"请核对{label}的数值与精度。")
            value = format(Decimal(value).normalize(), "f")
        values[key] = value
    if "minimum" in values and Decimal(values["minimum"]) > Decimal(values["maximum"]):
        raise ValidationError("最低金额不能高于最高金额。")
    return values


def terms_for(code, values):
    spec = catalog().get(code) if isinstance(code, str) else None
    if not spec:
        raise ValidationError("请选择专项类型。")
    inactive = ()
    if code in (Kind.PRIVATE_DOMAIN, Kind.TALENT) and isinstance(values, dict):
        inactive = ("rate",) if values.get("method") == "fixed" else ("fixed",)
    return normalize(spec["terms"], values, inactive)


def trial(code, terms, sample):
    terms = terms_for(code, terms)
    inactive = ()
    if terms.get("payout") == "stage":
        inactive = ("paid",)
    elif terms.get("method") == "fixed":
        inactive = ("base",)
    sample = normalize(catalog()[code]["samples"], sample, inactive)
    def amount(values, key):
        return Decimal(values[key])
    shares = []
    with localcontext() as ctx:
        ctx.prec = 50
        if code == Kind.RECRUITMENT_MILESTONE:
            total = amount(terms, sample["grade"] + "_" + sample["days"])
            if terms["payout"] == "cumulative":
                total -= amount(sample, "paid")
                if total < 0:
                    raise ValidationError("此前已发金额超过累计标准，请核对实际记录。")
        elif code in (Kind.DESIGN_FIXED, Kind.RECRUITMENT_OPTIMIZATION):
            total = amount(sample, "amount")
            if not amount(terms, "minimum") <= total <= amount(terms, "maximum"):
                raise ValidationError("核准金额应在此方案的范围内。")
            if code == Kind.RECRUITMENT_OPTIMIZATION:
                if amount(sample, "compensation") != 0:
                    raise ValidationError("此方案仅适用于零赔偿记录。")
                total *= amount(sample, "people")
        elif code == Kind.FINANCE_REWARD:
            base = amount(sample, "received") - amount(sample, "expense")
            if base < 0:
                raise ValidationError("项目支出超过到账金额，请核实奖励池。")
            total = round_money(base * amount(terms, "pool") / 100)
            manager = round_money(total * amount(terms, "manager") / 100)
            shares = [{"label": "财务经理", "amount": format(manager, ".2f")},
                      {"label": "财务专员", "amount": format(total - manager, ".2f")}]
        elif code in (Kind.PRIVATE_DOMAIN, Kind.TALENT):
            total = amount(terms, "fixed") if terms["method"] == "fixed" else amount(sample, "base") * amount(terms, "rate") / 100
        else:
            total = amount(sample, "amount") * (-1 if terms["direction"] == "deduct" else 1)
        return {"amount": format(round_money(total), ".2f"), "shares": shares}
