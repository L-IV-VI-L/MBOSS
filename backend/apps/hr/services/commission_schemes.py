"""方案规则和当前选择。工资、经营数据与既有确认结果不在此处写入。"""

import re
from decimal import Decimal
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from apps.pm.models import Project, ProjectMember
from .performance import create_plan
from ..models import CommissionScheme, ProjectSchemeOption, PersonalSchemeChoice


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
    if kind == "RANK" and set(rule) == {"kind", "rates"}:
        rates = rule["rates"]
        if isinstance(rates, list) and 0 < len(rates) <= 100:
            return {"kind": kind, "rates": [percent(value) for value in rates]}
    if kind == "EQUAL" and set(rule) == {"kind", "rate"}:
        return {"kind": kind, "rate": percent(rule["rate"])}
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


@transaction.atomic
def create_scheme(data, actor, key=None):
    name = data["plan_name"]
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name.strip()) > 128
        or data["basis"] not in ("GSV", "NET_SETTLEMENT", "NET_PROFIT")
        or type(data["manual_adjustment"]) is not bool
    ):
        raise ValidationError("请核对方案名称与计算方式。")
    rule = normalize_rule(data["rule"])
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
