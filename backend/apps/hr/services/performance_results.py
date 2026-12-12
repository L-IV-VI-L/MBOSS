"""按确定的输入和方案版本计算、确认及复核绩效结果。"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, DecimalException, localcontext
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.hr.models import Employee, RecordStatus
from apps.hr.payroll_models import PayrollAdjustment
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem, PerformanceItemComponent, PerformanceItemSource
from apps.hr.services.configured_performance import ComponentRun, execute_components
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.hr.services.performance import (
    CONFIGURED_ENGINE_VERSION, MAX_AMOUNT, WORKING_PRECISION, NoMatchingTier, UndefinedCompletionRate,
    _configuration, _definitions, _evaluate, performance_input_decimal,
)
from apps.hr.services.performance_inputs import (
    PROJECT_SETTLEMENT, SETTLEMENT_COMPLETION, _id, _month, _text, assert_performance_input_sources_current,
    lock_performance_input_source_projects,
)
from apps.hr.special_event_models import SpecialEvent
from kit.money import ZERO, round_money, sub


CONFIRMED = RecordStatus.CONFIRMED
CALCULATION_VERSION = "HR_PERFORMANCE_RESULT_V1"
CONFIGURED_CALCULATION_VERSION = "HR_PERFORMANCE_RESULT_COMPONENTS_1"
SPECIAL_CATEGORIES = {
    SpecialEvent.Type.RECRUITMENT_MILESTONE: PerformanceItem.Category.RECRUITMENT,
    SpecialEvent.Type.RECRUITMENT_OPTIMIZATION: PerformanceItem.Category.RECRUITMENT,
    SpecialEvent.Type.FINANCE_REWARD: PerformanceItem.Category.FINANCE_REWARD,
    SpecialEvent.Type.DESIGN_FIXED: PerformanceItem.Category.DESIGN_FIXED,
    SpecialEvent.Type.PRIVATE_DOMAIN: PerformanceItem.Category.PRIVATE_DOMAIN,
    SpecialEvent.Type.TALENT: PerformanceItem.Category.TALENT,
    SpecialEvent.Type.MANUAL: PerformanceItem.Category.MANUAL,
}


@dataclass(frozen=True, slots=True)
class PerformanceAmounts:
    """授权读取后的绩效金额，待处理金额保持为空。"""

    gross_amount: Decimal | None = None
    deduction_amount: Decimal | None = None
    manual_adjustment_amount: Decimal | None = None
    net_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Calculation:
    """单次计算的待持久化结果及精确执行数据。"""

    snapshot: dict
    amounts: PerformanceAmounts = PerformanceAmounts()
    incomplete_reason: str | None = None
    components: tuple[ComponentRun, ...] = ()


def _format(value):
    return None if value is None else format(value, "f")


def _item_identity(item):
    return [item.item_key, item.revision_no]


def _item_payload(item):
    return open_payroll_payload(item.amount_ciphertext, item.key_version, purpose="performance-item", identity=_item_identity(item))


def get_performance_item_amounts(item):
    """解密一版绩效金额。工资服务另行校验确认状态和任用。"""
    return PerformanceAmounts(**{
        name: None if value is None else Decimal(value) for name, value in _item_payload(item)["amounts"].items()
    })


def get_performance_item_snapshot(item):
    """读取授权范围内的计算过程与实际来源引用。"""
    return _item_payload(item)["calculation_snapshot"]


def get_performance_component_snapshot(component):
    """读取组件的精确执行值、采用分支及落分过程。"""
    return open_payroll_payload(
        component.amount_ciphertext, component.key_version, purpose="performance-component",
        identity=[*_item_identity(component.performance_item), component.component_id],
    )


def _validate_employment(employment, employee_id, start, end):
    if employment is None or employment.employee_id != employee_id or employment.status_code != CONFIRMED or (
        employment.hired_on > start or (employment.left_on is not None and employment.left_on < end)
    ):
        raise ValidationError("采用的来源必须属于覆盖事实发生期间的已确认任用。")


def _frozen_inputs(source, definitions):
    standard = {"personal_gmv": source.personal_gmv, "personal_gsv": source.personal_gsv,
                PROJECT_SETTLEMENT: source.settlement_amount}
    for candidates, value in (
        (("personal_ad_spend", "project_ad_spend"), source.ad_spend_amount),
        (("target_gsv", "target_settlement"), source.target_amount),
    ):
        selected = [code for code in candidates if code in definitions]
        if len(selected) == 1:
            standard[selected[0]] = value
    extra_values = source.extra_values or {}
    if not isinstance(extra_values, dict):
        raise ValidationError("已冻结的扩展输入结构不合法。")
    values = {}
    for code, (_, unit) in definitions.items():
        value = standard.get(code)
        if code in extra_values:
            extra = extra_values[code]
            if value is not None or not isinstance(extra, dict) or extra.get("unit_code") != unit:
                raise ValidationError("已冻结的输入位置或单位与方案定义不一致。")
            value = extra.get("value")
        values[code] = (None if value is None else performance_input_decimal(code, value), unit)
    return values


def _project_snapshot(source):
    snapshot = {
        "performance_input_id": source.pk, "input_revision_no": source.revision_no,
        "input_source_ids": list(source.sources.values_list("id", flat=True)),
        "member_plan_id": source.member_plan_id, "plan_version_id": source.plan_version_id,
        "plan_configuration_digest": source.plan_version.configuration_digest,
        "engine_version": source.plan_version.engine_version,
        "business_period_start": source.business_period_start.isoformat(),
        "business_period_end": source.business_period_end.isoformat(),
    }
    hours = (source.extra_source_manifest or {}).get("personal_live_seconds")
    from .commission_work_sources import SOURCES
    for code in SOURCES & (source.extra_source_manifest or {}).keys():
        snapshot[code] = source.extra_source_manifest[code]
    if source.profit_basis_result_id:
        snapshot["profit_basis_result_id"] = source.profit_basis_result_id
    if hours:
        snapshot["live_participant_ids"] = hours["source_version_ids"]
        snapshot["duration_seconds"] = hours["duration_seconds"]
    return snapshot


def _calculate_project(source):
    version, binding = source.plan_version, source.member_plan
    if version is None or binding is None or binding.plan_version_id != version.pk or binding.plan_id != version.plan_id:
        raise ValidationError("绩效输入未固定匹配的适用绑定和方案版本。")
    trial = binding.trial_snapshot
    if binding.status_code != CONFIRMED or version.status_code != CONFIRMED or (
        not isinstance(trial, dict) or trial.get("plan_version_id") != version.pk
        or trial.get("configuration_digest") != version.configuration_digest
    ):
        raise ValidationError("绩效输入所引用的绑定、方案版本及确认依据不一致。")
    # 自定义角色方案只能采用经过正式来源核对、已分配至本任用的输入。
    from apps.hr.models import ProjectCommissionRule, CommissionShare
    share = CommissionShare.objects.select_related("run").filter(source=source).first()
    if share is None and ProjectCommissionRule.objects.filter(plan_version=version).exists():
        raise ValidationError("自定义提成须通过项目角色月度核算办理。")
    project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
    if share is None and project_id and CommissionShare.objects.filter(
        employment_id=source.employment_id, run__project_id=project_id,
        run__role_code=binding.role_code, run__period_month=source.period_month,
    ).exists():
        raise ValidationError("该任用在本项目角色已有自定义提成，请先核对已确认来源。")
    snapshot = _project_snapshot(source)
    try:
        expression = _configuration(version)
        definitions = _definitions(version.input_schema, parameter=False)
        parameters = _definitions(version.parameter_values, parameter=True)
    except ValidationError:
        return Calculation(snapshot, incomplete_reason="此已确认方案的规则配置超出当前执行范围。")
    if version.engine_version == CONFIGURED_ENGINE_VERSION:
        if source.confirmed_penalty_amount not in (None, ZERO):
            return Calculation(snapshot, incomplete_reason="扣罚需核对已确认规则及可防重的原始事件。")
        try:
            values = _frozen_inputs(source, definitions)
        except ValidationError:
            return Calculation(snapshot, incomplete_reason="已冻结的输入位置或单位与方案定义不一致。")
        missing = [code for code, (value, _) in values.items() if value is None]
        run = execute_components(expression, values, parameters)
        reason = f"确认输入缺少必要指标：{'、'.join(missing)}。" if missing else run.failure
        amounts = PerformanceAmounts() if reason else PerformanceAmounts(run.gross, run.deduction, ZERO, run.net)
        if share is not None and not reason:
            from .commission_distribution import payment
            if run.deduction != ZERO:
                raise ValidationError("自定义提成分配只接受已核对的正向计提项。")
            bases=list(share.run.bases.all())
            mode = share.run.distribution_mode or share.run.rule.configuration["distribution"]["mode"]
            allocated = payment(share.run.rule,mode,bases,source.employee_id,run.net,
                {k:format(v,"f") for k,(v,_) in values.items()},share.run.member_count,share.ordinal)
            amounts = PerformanceAmounts(allocated, ZERO, ZERO, allocated)
            snapshot["commission_allocation"] = {
                "run": share.run_id, "revision": share.run.revision, "rule_id": share.run.rule_id,
                "project_id": share.run.project_id, "role_code": share.run.role_code,
                "total": str(run.net), "recipient_count": share.run.member_count, "ordinal": share.ordinal,
                "share": str(allocated),
                "distribution":mode,"basis_ids":[b.pk for b in bases],
            }
        return Calculation(snapshot, amounts, incomplete_reason=reason, components=run.components)
    component = version.components.get()
    rule = version.rules.get()
    run = {"input_values_snapshot": {}, "parameter_snapshot": {}, "rule_evaluation_snapshot": [],
           "unrounded_value": None, "result_value": None, "amount": None, "rounding_policy_code": version.rounding_policy_code}

    def unresolved(reason):
        return Calculation(snapshot, incomplete_reason=reason,
                           components=(ComponentRun(component, PerformanceItemComponent.Status.INCOMPLETE, run, reason),))

    try:
        values = _frozen_inputs(source, definitions)
    except ValidationError:
        return unresolved("已冻结的输入值或单位与方案定义不一致。")
    for name, references in (("input_values_snapshot", values), ("parameter_snapshot", parameters)):
        run[name] = {code: {"value": _format(value), "unit_code": unit, "value_type": "DECIMAL"}
                     for code, (value, unit) in references.items()}
    missing = [code for code, (value, _) in values.items() if value is None]
    if missing:
        return unresolved(f"确认输入缺少必要指标：{'、'.join(missing)}。")
    if source.confirmed_penalty_amount not in (None, ZERO):
        return unresolved("扣罚需核对已确认规则及可防重的原始事件。")
    trace, reason = [], None
    try:
        with localcontext() as context:
            context.prec = WORKING_PRECISION
            raw, unit = _evaluate(
                expression, {"input": values, "parameter": parameters}, engine_version=version.engine_version, trace=trace,
            )
            run["rule_evaluation_snapshot"] = [{
                "rule_id": rule.pk, "rule_code": rule.rule_code, "matched": True, "selected": True, "raw_value": _format(raw),
            }]
            run["unrounded_value"] = _format(raw)
            if unit != "CNY" or raw is None or not ZERO <= raw < MAX_AMOUNT:
                raise ValidationError("金额为负或超出存储范围。")
            amount = round_money(raw)
            if amount >= MAX_AMOUNT:
                raise ValidationError("金额落分后超出存储范围。")
    except NoMatchingTier:
        reason = "业务指标未命中已配置档位，需核对方案边界。"
    except UndefinedCompletionRate as exc:
        metric = "品牌结款" if exc.code == SETTLEMENT_COMPLETION else "品牌 GSV"
        reason = f"{metric}目标为零或无效，完成率待处理。"
    except (ValidationError, DecimalException):
        reason = "计算值、符号或精度不符合当前确认方案。"
    for kind in ("tier", "completion"):
        steps = [step for step in trace if step["kind"] == kind]
        if steps:
            run[f"{kind}_evaluation_snapshot"] = steps
    if reason is not None:
        return unresolved(reason)
    run["amount"] = _format(amount)
    return Calculation(snapshot, PerformanceAmounts(amount, ZERO, ZERO, amount),
                       components=(ComponentRun(component, PerformanceItemComponent.Status.CALCULATED, run),))


def _calculate_special(event):
    snapshot = {
        "special_event_id": event.pk, "event_revision_no": event.revision_no,
        "event_type_code": event.event_type_code, "occurred_on": event.occurred_on.isoformat(),
        "method": "CONFIRMED_MANUAL_AMOUNT",
    }
    if event.manual_amount is None:
        return Calculation(snapshot, incomplete_reason="专项来源仍缺少经确认的个人计薪金额。")
    gross, deduction = max(ZERO, event.manual_amount), max(ZERO, -event.manual_amount)
    return Calculation(snapshot, PerformanceAmounts(gross, deduction, ZERO, sub(gross, deduction)))


def _load_source(performance_input_id, special_event_id):
    if (performance_input_id is None) == (special_event_id is None):
        raise ValidationError("请选择一份绩效输入或一份已归属个人的专项事实。")
    if performance_input_id is not None:
        source = PerformanceInput.objects.select_related("employment", "member_plan", "plan_version").filter(
            pk=_id(performance_input_id, "performance_input_id"), status_code=CONFIRMED,
        ).first()
        if source is None:
            raise ValidationError({"performance_input_id": "请选择已确认的绩效输入版本。"})
        return source, source.employee_id, source.employment, source.input_key, {"performance_input_id": source.pk}

    source = SpecialEvent.objects.select_related("beneficiary_employment").filter(
        pk=_id(special_event_id, "special_event_id"), status_code=CONFIRMED,
    ).first()
    if source is None or source.beneficiary_employment_id is None:
        raise ValidationError({"special_event_id": "请选择已确认且明确归属任用的专项事实。"})
    employment = source.beneficiary_employment
    return source, employment.employee_id, employment, source.event_key, {"special_event_id": source.pk}


def _source_is_current(source):
    if isinstance(source, PerformanceInput):
        chain = PerformanceInput.objects.filter(input_key=source.input_key)
    else:
        chain = SpecialEvent.objects.filter(event_key=source.event_key)
    return source.status_code == CONFIRMED and not chain.filter(status_code=CONFIRMED, revision_no__gt=source.revision_no).exists()


@transaction.atomic
def calculate_performance_result(*, performance_input_id=None, special_event_id=None, supersedes_id=None,
                                 correction_reason=None, actor_id=None):
    """重送返回相同结果；选用新的确认来源时，经明确更正建立新版本。"""
    source, employee_id, employment, source_key, link = _load_source(performance_input_id, special_event_id)
    if isinstance(source, PerformanceInput):
        lock_performance_input_source_projects([source.pk])
    Employee.objects.select_for_update().get(pk=employee_id)
    # 等待员工锁期间，输入可能已被更正。重送仍返回原来保存的采用结果。
    existing = PerformanceItem.objects.filter(**link).first()
    if existing is not None and existing.status_code == CONFIRMED:
        return existing
    if not _source_is_current(source):
        raise ValidationError("该来源已有后续确认版本，请核对并选择应采用的版本。")
    if isinstance(source, PerformanceInput):
        assert_performance_input_sources_current(source.pk)
    if existing is not None:
        return existing
    origin = "INPUT" if isinstance(source, PerformanceInput) else "EVENT"
    item_key = sha256(f"{origin}:{source_key}".encode("utf-8")).hexdigest()
    previous = PerformanceItem.objects.filter(item_key=item_key).order_by("-revision_no").first()
    supersedes_id = _id(supersedes_id, "supersedes_id", optional=True)
    correction_reason = _text(correction_reason, "correction_reason", optional=True)
    if (previous.pk if previous else None) != supersedes_id or (previous is not None and correction_reason is None):
        raise ValidationError({"supersedes_id": "新来源重算须指定最新的绩效结果和更正原因。"})
    if previous is not None and (previous.employee_id, previous.employment_id, previous.period_month) != (
        employee_id, employment.pk if employment else None, source.period_month,
    ):
        raise ValidationError("更正须保留原员工、任用及核算月。")

    if isinstance(source, PerformanceInput):
        from apps.pm.models import RoleMonthBasis
        from .commission_distribution import dates
        lower,upper=dates(list(RoleMonthBasis.objects.filter(commission_runs__shares__source=source)),source.member,
                          source.business_period_start,source.business_period_end)
        _validate_employment(employment, employee_id, lower, upper - timedelta(days=1))
        outcome = _calculate_project(source)
        fields = {"category_code": PerformanceItem.Category.PROJECT_ROLE, "member_id": source.member_id,
                  "member_plan_id": source.member_plan_id, "plan_version_id": source.plan_version_id}
    else:
        _validate_employment(employment, employee_id, source.occurred_on, source.occurred_on)
        outcome = _calculate_special(source)
        fields = {"category_code": SPECIAL_CATEGORIES[source.event_type_code]}
    record = PerformanceItem(
        **fields, **link, item_key=item_key, employee_id=employee_id, employment=employment,
        period_month=source.period_month, revision_no=previous.revision_no + 1 if previous else 1,
        supersedes=previous, calculation_version=(
            CONFIGURED_CALCULATION_VERSION if outcome.snapshot.get("engine_version") == CONFIGURED_ENGINE_VERSION
            else CALCULATION_VERSION
        ), correction_reason=correction_reason,
        status_code=RecordStatus.INCOMPLETE if outcome.incomplete_reason else RecordStatus.DRAFT,
        incomplete_reason=outcome.incomplete_reason, created_by_id=actor_id, updated_by_id=actor_id,
    )
    payload = {"amounts": {name: _format(getattr(outcome.amounts, name)) for name in (
        "gross_amount", "deduction_amount", "manual_adjustment_amount", "net_amount",
    )}, "calculation_snapshot": outcome.snapshot}
    record.amount_ciphertext, record.key_version = seal_payroll_payload(payload, purpose="performance-item", identity=_item_identity(record))
    record.save(force_insert=True)
    if isinstance(source, PerformanceInput):
        PerformanceItemSource.objects.create(
            performance_item=record, performance_input=source, source_kind_code=PerformanceItemSource.Kind.INPUT,
            line_no=1, source_usage_key=f"INPUT:{source.pk}", created_by_id=actor_id, updated_by_id=actor_id,
        )
    for component_run in outcome.components:
        _save_component(record, component_run, actor_id)
    return record


def _save_component(record, run, actor_id):
    component = run.component
    identity = [*_item_identity(record), component.pk]
    ciphertext, key_version = seal_payroll_payload(run.snapshot, purpose="performance-component", identity=identity)
    PerformanceItemComponent.objects.create(
        performance_item=record, component=component, execution_order=component.evaluation_order,
        status_code=run.status, failure_detail=run.failure, execution_digest=sha256(ciphertext).hexdigest(),
        amount_ciphertext=ciphertext, key_version=key_version, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def confirm_performance_result(performance_item_id, *, actor_id=None):
    """确认仍有效的完整计算，已确认版本的重送保持原结果。"""
    record_id = _id(performance_item_id, "performance_item_id")
    reference = PerformanceItem.objects.filter(pk=record_id).values_list("employee_id", "performance_input_id").first()
    if reference is None:
        raise ValidationError({"performance_item_id": "绩效结果不存在。"})
    employee_id, input_id = reference
    if input_id is not None:
        lock_performance_input_source_projects([input_id])
    Employee.objects.select_for_update().get(pk=employee_id)
    record = PerformanceItem.objects.select_related("performance_input", "special_event").get(pk=record_id)
    if record.status_code == CONFIRMED:
        return record
    source = record.performance_input or record.special_event
    if record.status_code != RecordStatus.DRAFT or hasattr(record, "successor") or not _source_is_current(source):
        raise ValidationError("仅可确认采用当前来源且计算完整的绩效结果。")
    if isinstance(source, PerformanceInput):
        assert_performance_input_sources_current(source.pk)
    if get_performance_item_amounts(record).net_amount is None:
        raise ValidationError("此绩效结果的应计金额尚未确定。")
    if record.special_event_id is not None and PayrollAdjustment.objects.filter(
        employment_id=record.employment_id, special_event__event_key=source.event_key, status_code=CONFIRMED,
    ).exists():
        raise ValidationError("同一专项事实已经确认为工资级调整，不能再次确认为绩效结果。")
    record.status_code = CONFIRMED
    record.confirmed_at = timezone.now()
    record.confirmed_by_id = actor_id
    record.updated_by_id = actor_id
    record.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"])
    return record


def list_performance_results(*, period_month, employee_id=None, employment_id=None):
    """读取指定核算月的结果版本及明细关联，金额由受控服务解密。"""
    results = PerformanceItem.objects.filter(period_month=_month(period_month))
    for field, value in (("employee_id", employee_id), ("employment_id", employment_id)):
        if value is not None:
            results = results.filter(**{field: _id(value, field)})
    return results.select_related("employee", "employment", "member_plan", "plan_version", "special_event").prefetch_related(
        "components", "sources",
    ).order_by("employee_id", "item_key", "-revision_no")
