"""经办人明确选择不计薪后，按已有配置引擎试算并发布整月 ROI 方案。"""
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.hr.models import MemberPlan, RecordStatus
from apps.pm.models import Project, ProjectMember
from .performance import (ROOM_ROLES, _decimal, _period, confirm_member_plan, create_configured_plan_version,
                          create_plan, trial_plan_breakdown)


PAYOUT_MODE = "METRIC_ONLY"
TEMPLATE = "ROOM_MONTHLY_ROI_V1"
PERSONAL_INPUTS = ("personal_gsv", "personal_ad_spend")


def room_plan_rows():
    """工作台与项目详情共用版本状态，不把被后续确认替代的记录当作当前绑定。"""
    revisions = MemberPlan.objects.filter(supersedes_id=OuterRef("pk"), status_code=RecordStatus.CONFIRMED)
    from .project_role_plans import TEMPLATE as paid_template
    return MemberPlan.objects.filter(scope_code=MemberPlan.Scope.ROOM).filter(
        Q(trial_snapshot__template__isnull=True) | ~Q(trial_snapshot__template=paid_template)).select_related(
        "project_room__project", "project_room__room", "plan", "plan_version",
    ).annotate(is_replaced=Exists(revisions))


def roi_components():
    """ROI 为信息项；金额项的零元仅在经办人明确选择该计薪方式后启用。"""
    ratio = {"kind": "call", "operator": "DIV", "arguments": [{"kind": "input", "code": k} for k in PERSONAL_INPUTS]}
    zero = {"kind": "constant", "unit_code": "CNY", "value_type": "DECIMAL", "value": "0"}
    always = {"kind": "constant", "unit_code": "BOOLEAN", "value_type": "BOOLEAN", "value": True}
    return [
        {"code": code, "name": name, "unit_code": unit, "contribution": contribution, "match_policy": "FIRST_MATCH",
         "negative_policy": "INCOMPLETE", "no_match_policy": "INCOMPLETE",
         "rules": [{"code": code + "_rule", "expression": expression, "condition": always}]}
        for code, name, unit, contribution, expression in (
            ("monthly_roi", "个人月 ROI", "RATIO", "INFORMATION", ratio),
            ("metric_only_pay", "仅记录指标，计薪贡献零元", "CNY", "ADD", zero),
        )
    ]


def require_room_role(room, role_code, valid_from, valid_to):
    """锁定目标项目，并确认目标角色与绑定期间有交集。"""
    _period(valid_from, valid_to)
    if not isinstance(role_code, str) or role_code not in ROOM_ROLES:
        raise ValidationError("请选择实际直播间角色。")
    # 与项目成员维护采用相同的项目锁，防止核实角色后成员关系被并发更改。
    Project.objects.select_for_update().get(pk=room.project_id)
    members = ProjectMember.objects.filter(project_room=room, role_code=role_code, status_code=RecordStatus.CONFIRMED)
    members = members.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=valid_from))
    if valid_to:
        members = members.filter(valid_from__lt=valid_to)
    if not members.exists():
        raise ValidationError("所选期间内该项目直播间没有此角色的已确认成员。")


@transaction.atomic
def reuse_roi_plan(*, source, room, role_code, valid_from, valid_to, actor_id):
    """复用已确认版本，以相同试算核对目标；重复提交只产生一条关系。"""
    require_room_role(room, role_code, valid_from, valid_to)
    if source.trial_snapshot.get("template") != TEMPLATE or source.plan_version.status_code != RecordStatus.CONFIRMED:
        raise ValidationError("请选择已发布的整月 ROI 方案。")
    same = MemberPlan.objects.filter(project_room=room, scope_code=MemberPlan.Scope.ROOM, role_code=role_code,
        valid_from=valid_from, valid_to=valid_to, plan_version_id=source.plan_version_id,
        status_code=RecordStatus.CONFIRMED).exclude(revisions__status_code=RecordStatus.CONFIRMED).first()
    if same:
        return same
    samples = [{key: item[key] for key in ("inputs", "expected")} for item in source.trial_snapshot["samples"]]
    binding = confirm_member_plan(version_id=source.plan_version_id, scope_code=MemberPlan.Scope.ROOM,
        scope_id=room.pk, role_code=role_code, valid_from=valid_from, valid_to=valid_to, samples=samples, actor_id=actor_id)
    binding.trial_snapshot.update(template=TEMPLATE, expected_roi=source.trial_snapshot["expected_roi"])
    binding.save(update_fields=["trial_snapshot"])
    return binding


@transaction.atomic
def publish_roi_plan(*, room, role_code, plan_name, valid_from, valid_to, payout_mode,
                     sample_gsv, sample_spend, expected_roi, actor_id):
    """在同一事务固定方案、试算证据和绑定；不替换同期间现有配置。"""
    require_room_role(room, role_code, valid_from, valid_to)
    if payout_mode != PAYOUT_MODE:
        raise ValidationError("请选择仅核对 ROI、计薪贡献 0 元的方式。")
    # 统一零的指数表示，避免零值带极大正指数时扩展为无意义的超长试算文本。
    gsv, spend, expectation = (_decimal(v) or Decimal(0) for v in (sample_gsv, sample_spend, expected_roi))
    if gsv < 0 or spend <= 0 or expectation < 0:
        raise ValidationError("试算 GSV 和预期 ROI 须非负，消耗须大于零。")
    if not isinstance(plan_name, str) or not 1 <= len(plan_name.strip()) <= 128:
        raise ValidationError("请填写 1 至 128 字的方案名称。")
    inputs = {"personal_gsv": format(gsv, "f"), "personal_ad_spend": format(spend, "f")}
    # 同一操作者重送相同业务意图时返回上次绑定。其他情形由原服务检查重叠，保留旧版本。
    current = MemberPlan.objects.select_related("plan").filter(
        project_room=room, scope_code=MemberPlan.Scope.ROOM, role_code=role_code, valid_from=valid_from,
        valid_to=valid_to, created_by_id=actor_id, status_code=RecordStatus.CONFIRMED,
    ).exclude(revisions__status_code=RecordStatus.CONFIRMED).first()
    if (current and current.plan.name == plan_name.strip()
            and isinstance(current.trial_snapshot, dict) and current.trial_snapshot.get("template") == TEMPLATE):
        stored = current.trial_snapshot["samples"][0]["inputs"]
        if (Decimal(stored["personal_gsv"]) == gsv and Decimal(stored["personal_ad_spend"]) == spend
                and Decimal(current.trial_snapshot["expected_roi"]) == expectation):
            return current
    plan = create_plan(plan_code="roi_" + uuid4().hex[:28], name=plan_name, actor_id=actor_id)
    version = create_configured_plan_version(
        plan_id=plan.pk, valid_from=valid_from, valid_to=valid_to, actor_id=actor_id,
        input_schema=[{"code": key, "unit_code": "CNY", "value_type": "DECIMAL"} for key in PERSONAL_INPUTS],
        parameter_values=[], components=roi_components(),
    )
    amount, trial = trial_plan_breakdown(version_id=version.pk, inputs=inputs)
    if trial.failure or amount != 0:
        raise ValidationError(trial.failure or "方案试算计薪贡献须为零。")
    # 经办试算核对到八位；实际业务仍采用引擎保留的个人 GSV 与消耗精度。
    result = Decimal(trial.components[0].snapshot["result_value"])
    if result.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP) != expectation:
        raise ValidationError("试算预期 ROI 与方案计算结果不符，请按八位小数以内核对。")
    binding = confirm_member_plan(version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=room.pk,
        role_code=role_code, valid_from=valid_from, valid_to=valid_to, samples=[{"inputs": inputs, "expected": "0"}],
        actor_id=actor_id)
    binding.trial_snapshot.update(template=TEMPLATE, expected_roi=format(expectation, "f"))
    binding.save(update_fields=["trial_snapshot"])
    return binding
