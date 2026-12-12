"""管理项目角色的整份提成草稿，并在发布时生成可追溯的正式计薪版本。"""

import json
import re
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from apps.pm.models import Project
from apps.rbac.services.policy import PolicyDenied
from apps.hr.models import ProjectCommissionRule, RecordStatus
from apps.hr.services.commission_formula import CommissionFormula, eligible_recipients, equal_share_amount, source_code, trial_shares
from apps.hr.services.performance import (
    MANAGEMENT_ROLES, ROOM_ROLES, create_configured_plan_version, create_plan, trial_plan_version,
)


def _draft_fields(data):
    if not isinstance(data, dict) or set(data) != {"role_code", "name", "effective_month", "configuration", "sample_inputs"}:
        raise ValidationError("草稿字段不完整。")
    name = data["name"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 128:
        raise ValidationError("请输入一至 128 个字符的方案名称。")
    role = data["role_code"]
    if not isinstance(role, str) or role not in ROOM_ROLES | MANAGEMENT_ROLES:
        raise ValidationError("请选择项目业务角色。")
    month = data["effective_month"]
    if not isinstance(month, str) or not re.fullmatch(r"[1-9][0-9]{3}-(?:0[1-9]|1[0-2])", month):
        raise ValidationError("请选择生效业务月。")
    # 草稿可保留未完成的分支与离开表单前的状态。正式发布重新编译，不接受展示用状态参与计薪。
    for field in ("configuration", "sample_inputs"):
        if not isinstance(data[field], dict) or len(json.dumps(data[field], ensure_ascii=False)) > 64000:
            raise ValidationError("配置或试算输入无效。")
    return {**data, "name": name.strip(), "effective_month": date.fromisoformat(month + "-01")}


def _locked_draft(project_id, rule_id, revision):
    if type(rule_id) is not int or type(revision) is not int or revision < 1:
        raise ValidationError("请重新读取草稿编号及版本。")
    rule = ProjectCommissionRule.objects.select_for_update().filter(project_id=project_id, pk=rule_id, archived_at__isnull=True).first()
    if rule is None or rule.revision != revision or rule.plan_version_id:
        raise ValidationError("该草稿已更改或发布，请重新读取。")
    return rule


def archive_draft(*, project_id, rule_id, revision, actor_id):
    """复用草稿锁及版本保护，已发布的规则不能移除。"""
    rule = _locked_draft(project_id, rule_id, revision)
    if rule.created_by_id != actor_id:
        raise PolicyDenied("scope")
    rule.archived_at = timezone.now()
    rule.updated_by_id = actor_id
    rule.revision += 1
    rule.save(update_fields=["archived_at", "updated_by", "revision", "updated_at"])
    return rule


@transaction.atomic
def save_draft(*, project_id, actor_id, data, rule_id=None, revision=None):
    """锁定项目及原草稿，阻止并发覆盖和发布后写入。"""
    fields = _draft_fields(data)
    Project.objects.select_for_update().get(pk=project_id)
    if rule_id is None:
        if revision is not None:
            raise ValidationError("新建草稿无需指定版本。")
        return ProjectCommissionRule.objects.create(project_id=project_id, created_by_id=actor_id, updated_by_id=actor_id, **fields)
    rule = _locked_draft(project_id, rule_id, revision)
    for key, value in fields.items():
        setattr(rule, key, value)
    rule.revision += 1
    rule.updated_by_id = actor_id
    rule.save(update_fields=[*fields, "revision", "updated_by", "updated_at"])
    return rule


def trial_configuration(configuration, sample_inputs, recipients=None):
    """输入仅作为模拟数值，仅返回引擎实际命中的明细。"""
    formula = CommissionFormula(configuration)
    if recipients is None:
        return formula.trial(sample_inputs)
    distribution = configuration["distribution"]
    rank_key = next((key for key, source in formula.inputs.items() if source == "RANK"), None)
    eligible = eligible_recipients(distribution, recipients, require_rank=rank_key is not None)
    if rank_key is not None or (distribution["mode"]=="INDEPENDENT" and distribution.get("rank") is not None):
        if not isinstance(sample_inputs, dict):
            raise ValidationError("请填写有效的试算数据。")
        # 以每位合格人员自己的名次覆盖示例名次，其余试算来源保留。该分支仅用于独立计提。
        shares = []
        total = Decimal("0.00")
        for rank in sorted({rank for rank,_ in eligible.values()}):
            tied=sorted(p for p,(place,_) in eligible.items() if place==rank)
            positions=[i for i in range(rank,rank+len(tied)) if distribution.get("rank") in (None,i)]
            trials=[formula.trial({**sample_inputs,rank_key:i} if rank_key else sample_inputs) for i in positions]
            prize=sum(Decimal(t["amount"]) for t in trials)
            for ordinal,p in enumerate(tied):
                amount=equal_share_amount(prize,len(tied),ordinal)
                shares.append({"id":p,**trials[0],"amount":format(amount,".2f"),"occupied_ranks":positions})
                total+=amount
        shares.sort(key=lambda s:s["id"])
        # 如另填有独立试算样例，保留其自身的金额与明细；各人员分额始终来自上方各自的计算。
        if rank_key is None or sample_inputs.get(rank_key) not in (None, ""):
            result = formula.trial(sample_inputs)
        else:
            first = shares[0]
            result = {"amount": first["amount"], "details": first["details"], "sample_recipient_id": first["id"]}
        return {**result, "total": format(total, ".2f"), "recipient_count": len(shares), "shares": shares}
    result = formula.trial(sample_inputs)
    result.update(trial_shares(Decimal(result["amount"]), distribution, eligible))
    return result


@transaction.atomic
def publish_rule(*, project_id, rule_id, revision, actor_id):
    """整份配置与适用月份一并冻结；按相同原始维度生成可执行版本。"""
    Project.objects.select_for_update().get(pk=project_id)
    rule = _locked_draft(project_id, rule_id, revision)
    if ProjectCommissionRule.objects.filter(project_id=project_id, role_code=rule.role_code,
                                            published_month=rule.effective_month).exists():
        raise ValidationError("该项目角色在此月已有发布版本。")
    compiler = CommissionFormula(rule.configuration, publish=True)
    if rule.role_code in MANAGEMENT_ROLES and any(
        source_code(source).startswith("personal_") for source in compiler.inputs.values()
    ):
        raise ValidationError("项目管理角色缺少本人直播间归因，请改用项目来源。")
    expected = compiler.trial(rule.sample_inputs)["amount"]
    plan = create_plan(plan_code=f"ProjectCommission{rule.pk}", name=rule.name, actor_id=actor_id)
    version = create_configured_plan_version(plan_id=plan.pk, valid_from=rule.effective_month,
                                             **compiler.version_fields(), actor_id=actor_id)
    actual = trial_plan_version(version_id=version.pk, inputs=compiler.sample_values(rule.sample_inputs))
    if format(actual, ".2f") != expected:
        raise ValidationError("正式版本与试算金额不同。")
    version.status_code = RecordStatus.CONFIRMED
    version.confirmed_at = timezone.now()
    version.confirmed_by_id = actor_id
    version.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_at"])
    rule.published_month = rule.effective_month
    rule.plan_version = version
    rule.revision += 1
    rule.updated_by_id = actor_id
    rule.save(update_fields=["published_month", "plan_version", "revision", "updated_by", "updated_at"])
    return rule


def effective_project_rules(project_id, business_month):
    """正式核算与列表共用这一组可用版本，各角色首先匹配最近生效月。"""
    return ProjectCommissionRule.objects.select_related("plan_version__plan").filter(
        project_id=project_id, published_month__lte=business_month.replace(day=1),
        plan_version__status_code=RecordStatus.CONFIRMED,
    ).order_by("-published_month")


def resolve_project_rule(project_id, role_code, business_month):
    """按核算业务月与实际角色选最近已生效版本，排除草稿和其他项目。"""
    return effective_project_rules(project_id, business_month).filter(role_code=role_code).first()
