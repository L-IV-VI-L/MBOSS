"""方案规则和当前选择。工资、经营数据与既有确认结果不在此处写入。"""

import json
import re
from decimal import Decimal
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from apps.pm.models import Project, ProjectMember
from .performance import create_plan
from ..models import CommissionScheme, PerformancePlan, ProjectSchemeOption, PersonalSchemeChoice


MONEY_BASES = {"GSV": "PROJECT_GSV", "NET_SETTLEMENT": "PROJECT_NET_SETTLEMENT", "NET_PROFIT": "PROJECT_NET_PROFIT"}
EXTENDED_RULES = ("FIXED", "HOURLY", "PERCENT_OF", "WHOLE", "PROGRESSIVE")


def amount_text(value):
    """金额及档位上限按元输入，保留原始十进制文本。"""
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,13})(?:\.\d{1,2})?", value):
        raise ValidationError("金额应为非负数，最多两位小数。")
    return value


def percent(value):
    """表单录入百分数，使用十进制文本保存精度。"""
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"(?:0|[1-9]\d{0,2})(?:\.\d{1,4})?", value)
        or Decimal(value) > 100
    ):
        raise ValidationError("佣金比例应在 0 到 100 之间，最多四位小数。")
    return value


def normalize_rule(rule):
    if not isinstance(rule, dict):
        raise ValidationError("请填写佣金规则。")
    kind = rule.get("kind")
    if kind == "FORMULA":
        from .commission_formula import CommissionFormula
        from .performance import ROOM_ROLES, MANAGEMENT_ROLES

        if (set(rule) != {"kind", "role", "configuration", "sample_inputs"}
                or not isinstance(rule["role"], str) or rule["role"] not in ROOM_ROLES | MANAGEMENT_ROLES
                or len(json.dumps(rule, ensure_ascii=False)) > 64000):
            raise ValidationError("请核对模板角色、公式和试算输入。")
        # 跨项目复用只存规则定义与示例，项目、结算单和人员绑定在应用时另行指定。
        CommissionFormula(rule["configuration"])
        if not isinstance(rule["sample_inputs"], dict):
            raise ValidationError("请填写方案的试算样例。")
        return rule
    if kind == "RANK" and set(rule) == {"kind", "rates"}:
        rates = rule["rates"]
        if isinstance(rates, list) and 0 < len(rates) <= 100:
            return {"kind": kind, "rates": [percent(value) for value in rates]}
    if kind in ("EQUAL", "PERCENT_OF") and set(rule) == {"kind", "rate"}:
        return {"kind": kind, "rate": percent(rule["rate"])}
    if kind in ("FIXED", "HOURLY") and set(rule) == {"kind", "amount"}:
        return {"kind": kind, "amount": amount_text(rule["amount"])}
    if kind in ("WHOLE", "PROGRESSIVE") and set(rule) == {"kind", "bands"}:
        bands = rule["bands"]
        if not isinstance(bands, list) or not 2 <= len(bands) <= 8:
            raise ValidationError("请配置二至八个连续档位。")
        previous = Decimal(0)
        for i, band in enumerate(bands):
            last = i == len(bands) - 1
            fields = {"upper", "percent"}
            if kind == "WHOLE" and not last:
                fields.add("inclusive")
            if not isinstance(band, dict) or set(band) != fields:
                raise ValidationError("请核对各档上限、边界和比例。")
            percent(band["percent"])
            if "inclusive" in fields and type(band["inclusive"]) is not bool:
                raise ValidationError("请指定等于上限时计入哪档。")
            if last:
                if band["upper"] is not None:
                    raise ValidationError("末档须覆盖剩余全部金额。")
            else:
                upper = Decimal(amount_text(band["upper"]))
                if upper <= previous:
                    raise ValidationError("档位上限须从零起严格递增。")
                previous = upper
        return {"kind": kind, "bands": bands}
    if (
        kind == "POSITION"
        and set(rule) == {"kind", "rate", "position_id"}
        and type(rule["position_id"]) is int
        and rule["position_id"] > 0
    ):
        return {
            "kind": kind,
            "rate": percent(rule["rate"]),
            "position_id": rule["position_id"],
        }
    raise ValidationError("佣金规则无效。")


def scheme_calculation(rule):
    """新通用模板向试算和项目复制提供同一份可执行算式。"""
    kind = rule["kind"]
    if kind == "FIXED":
        return {"type": kind, "amount": rule["amount"]}
    if kind == "HOURLY":
        return {"type": kind, "input": "base", "hourly_rate": rule["amount"]}
    if kind == "PERCENT_OF":
        return {"type": kind, "input": "base", "percent": rule["rate"]}
    if kind == "PROGRESSIVE":
        return {"type": kind, "input": "base", "bands": rule["bands"]}
    if kind == "WHOLE":
        return {"type": "CONDITIONAL", "input": "base", "branches": [
            {"upper": b["upper"], "inclusive": b.get("inclusive", False),
             "calculation": {"type": "PERCENT_OF", "input": "base", "percent": b["percent"]}}
            for b in rule["bands"]
        ]}


def validate_basis(basis, kind):
    required = {"FIXED": "FIXED_AMOUNT", "HOURLY": "LIVE_HOURS", "FORMULA": "FORMULA"}.get(kind)
    if not isinstance(basis, str) or (basis != required if required else basis not in MONEY_BASES):
        raise ValidationError("计算依据与规则不匹配。")


def validated_scheme(data):
    """创建和编辑共用规则标准化、金额精度和公式试算约束。"""
    name = data["plan_name"]
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name.strip()) > 128
        or type(data["manual_adjustment"]) is not bool
    ):
        raise ValidationError("请核对方案名称与计算方式。")
    rule = normalize_rule(data["rule"])
    validate_basis(data["basis"], rule["kind"])
    if rule["kind"] == "FORMULA":
        from .commission_formula import CommissionFormula
        CommissionFormula(rule["configuration"]).trial(rule["sample_inputs"])
    return name.strip(), rule


def library_schemes():
    """仅投影是否允许修改，不能通过全局模板返回其他项目和人员。"""
    projects = ProjectSchemeOption.objects.filter(scheme_id=OuterRef("pk"))
    used = PerformancePlan.objects.filter(pk=OuterRef("plan_id")).filter(
        Q(versions__isnull=False) | Q(member_plans__isnull=False)
    )
    return CommissionScheme.objects.select_related("plan").filter(plan__is_active=True).annotate(
        referenced=Exists(projects) | Exists(used)
    )


def change_scheme(row, actor, data):
    """调用者已在授权事务中锁定模板与主档。移除保留编号及保存请求键。"""
    if data is None:
        row.plan.is_active = False
    else:
        row.plan.name, row.rule = validated_scheme(data)
        row.basis = data["basis"]
        row.manual_adjustment = data["manual_adjustment"]
    row.plan.updated_by_id = actor
    row.plan.save(update_fields=["name", "is_active", "updated_by", "updated_at"])
    row.revision += 1
    row.updated_by_id = actor
    row.save(update_fields=["basis", "rule", "manual_adjustment", "revision", "updated_by", "updated_at"])


@transaction.atomic
def create_scheme(data, actor, key=None):
    name, rule = validated_scheme(data)
    # 同一账号重送同一次保存不重复建档；同名的新方案仍可独立创建。
    token = uuid4()
    if key is not None:
        try:
            token = uuid5(NAMESPACE_URL, f"mboss:hr:scheme:{actor}:{UUID(key)}")
        except (ValueError, TypeError):
            raise ValidationError("保存请求编号无效。")
    code = "S" + token.hex[:31]
    existing = (
        CommissionScheme.objects.select_related("plan")
        .filter(plan__plan_code=code)
        .first()
    )
    if existing is not None:
        if not existing.plan.is_active:
            raise ValidationError("该方案已移除，请重新建档。")
        if (
            existing.plan.name,
            existing.basis,
            existing.rule,
            existing.manual_adjustment,
        ) != (name.strip(), data["basis"], rule, data["manual_adjustment"]):
            raise ValidationError("同一保存请求的内容已变化。")
        return existing
    plan = create_plan(plan_code=code, name=name, actor_id=actor)
    return CommissionScheme.objects.create(
        plan=plan,
        basis=data["basis"],
        rule=rule,
        manual_adjustment=data["manual_adjustment"],
        created_by_id=actor,
    )


def current_members(project):
    """全员绑定只采用办理当天仍在项目内的确认关系，名单与房间角色合并。"""
    today = timezone.localdate()
    return ProjectMember.objects.filter(
        project=project, status_code="CONFIRMED", valid_from__lte=today
    ).filter(Q(valid_to=None) | Q(valid_to__gt=today))


@transaction.atomic
def choose_scheme(project, scheme, employees, actor):
    # 所有个人改选与批量绑定均串行锁定同一项目，避免同人存在两个当前方案。
    Project.objects.select_for_update().get(pk=project.pk)
    option, _ = ProjectSchemeOption.objects.get_or_create(
        project=project, scheme=scheme, defaults={"created_by_id": actor}
    )
    for employee in sorted(employees):
        PersonalSchemeChoice.objects.update_or_create(
            project=project,
            employee_id=employee,
            defaults={"option": option, "updated_by_id": actor},
        )
    return option
