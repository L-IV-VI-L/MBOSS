"""按确认的项目、任用、成员和当月来源生成人员绩效，供工资初审采用。"""

import json
from datetime import timedelta
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.hr.models import Employee, Employment
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.pm.models import MonthlyMetric, MonthlyTarget, Project

from .monthly_roi import room_roi_coverage, uses_duty_gsv
from .monthly_roi_workbench import month_end
from .performance import PERSONAL_MONTH_ROI, _definitions, trial_plan_version
from .performance_hours import LIVE_SECONDS, hours_evidence
from .performance_inputs import (
    ATTRIBUTION_FIELDS,
    _attributions,
    _binding,
    _confirmed_project_settlement,
    SETTLEMENT_AMOUNTS,
    _member,
    _take_metrics,
    month_source_usage,
    monthly_coverage_issues,
    record_performance_input,
    with_current_month_source,
)
from .performance_results import (
    calculate_performance_result,
    confirm_performance_result,
)


def month_evidence(binding, member, month, end, settlement_id, note, *, authorize_sources=None, bases=(), salary_selection=None, protect=None, custom=False):
    """按成员实际参与范围读取当月已确认来源，返回可复核的金额与凭据。"""
    from .commission_distribution import dates, inputs, person
    from . import commission_work_sources as work
    definitions = _definitions(binding.plan_version.input_schema, parameter=False)
    lower, upper = dates(bases, member, month, end, duty_only=custom and definitions.keys() == {work.SUB})
    _member(binding, member.pk, member.employee_id, lower, upper)
    jobs = list(
        Employment.objects.filter(
            employee_id=member.employee_id, hired_on__lte=lower, status_code="CONFIRMED"
        ).filter(Q(left_on__isnull=True) | Q(left_on__gte=upper - timedelta(days=1)))[:2]
    )
    if len(jobs) != 1:
        raise ValidationError("整月初审需要该员工唯一且覆盖本月的已确认任用。")
    job = jobs[0]
    approved,_=inputs(bases,member.employee_id,definitions)
    if any(person(b,member.employee_id)["job"]!=job.pk for b in bases):
        raise ValidationError("任用与项目经理确认的归属单不一致。")
    work_codes = work.SOURCES & definitions.keys()
    if work_codes and not custom:
        raise ValidationError("顶班及项目底薪请从项目角色方案的当月核算入口办理。")
    extras, manifests = work.collect(work_codes, member, job.pk, month, end, settlement_id, salary_selection, protect)
    definitions={key:value for key,value in definitions.items() if key not in approved and key not in extras}
    metric_needed, target_needed = month_source_usage(definitions, managed=False)
    lookup = dict(project_id=member.project_id, period_month=month)
    metric = (
        with_current_month_source(MonthlyMetric.objects.filter(**lookup)).first() if metric_needed else None
    )
    target = (
        with_current_month_source(MonthlyTarget.objects.filter(**lookup)).first() if target_needed else None
    )
    ids = []
    coverage = None
    if definitions.keys() & ATTRIBUTION_FIELDS.keys() or PERSONAL_MONTH_ROI in definitions:
        coverage = room_roi_coverage(
            member.employee_id, member.project_room_id, member.role_code, month, end, None, job.pk,
            use_duty=uses_duty_gsv(definitions),
        )
        ids = coverage["expected_attribution_ids"]
    from . import profit_basis
    profit = profit_basis.confirmed(member.project_id, month) if profit_basis.CODE in definitions else None
    origins = dict(attributions=ids, metric_id=metric.pk if metric else None,
                   target_id=target.pk if target else None, settlement_id=settlement_id)
    if bases:
        origins["basis_ids"]=[b.pk for b in bases]
    if profit is not None:
        origins["profit_basis_id"] = profit.pk
    if coverage and coverage.get("duty_gsv"):
        origins["duty_decision_ids"] = [d["id"] for d in coverage["duty_gsv"]]
    hours = None
    if LIVE_SECONDS in definitions:
        hours = hours_evidence(member, job.pk, month, end)
        origins["live_participant_ids"] = hours[0]
    if manifests:
        origins["work_sources"] = manifests
    if authorize_sources:
        authorize_sources(definitions.keys() | work_codes, origins)
    if coverage is not None:
        issues = monthly_coverage_issues(coverage, definitions)
        if issues or any(p["member_id"] != member.pk for p in coverage["participants"]):
            raise ValidationError("本月参与段或所需个人归因尚未核齐。")
    rows = _attributions(ids, member, month, end, by_business_date=True)
    amounts, _, _, missing = _take_metrics(
        definitions, rows, metric, target, [], managed=False, scope_complete=True, full_month=True,
        personal_coverage=coverage, hours=hours, profit=profit
    )
    amounts.update(approved)
    amounts.update(extras)
    settled_codes = definitions.keys() & SETTLEMENT_AMOUNTS.keys()
    if settled_codes:
        source = _confirmed_project_settlement(settlement_id, member.project_id, month, end)
        if not source or not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise ValidationError("请选择本项目当月的确认结款并说明整月覆盖依据。")
        for code in settled_codes:
            value = getattr(source, SETTLEMENT_AMOUNTS[code])
            if value is None:
                raise ValidationError("所选财务原单缺少方案采用的结款金额。")
            amounts[code] = value
    elif (settlement_id is not None or note) and "personal_settlement" not in approved:
        raise ValidationError("本方案不采用结款依据。")
    if missing:
        if hours is not None and hours[1] is None:
            raise ValidationError("尚缺该月本人已确认的实播参与段，或参与段任用归属待核。")
        raise ValidationError("尚缺确认的经营来源或目标。")
    values = {k: format(v, "f") for k, v in amounts.items()}
    total = trial_plan_version(version_id=binding.plan_version_id, inputs=values)
    evidence = dict(
        inputs=values,
        member_id=member.pk,
        employment_id=job.pk,
        binding_id=binding.pk,
        plan_version_id=binding.plan_version_id,
        month=month.isoformat(),
        **origins,
        coverage=note,
        amount=str(total),
    )
    return job, total, evidence


@transaction.atomic
def review_paid_month(
    binding, member, month, settlement_id=None, note=None, *, version=None, reason=None, actor=None, authorize_sources=None
):
    """先预览来源和金额，确认时重新取数；更正沿用已有输入及绩效结果链。"""
    Project.objects.select_for_update().get(pk=member.project_id)
    Employee.objects.select_for_update().get(pk=member.employee_id)
    end = month_end(month)
    binding = _binding(binding.pk, binding.plan_version_id, month, end)
    job, total, evidence = month_evidence(binding, member, month, end, settlement_id, note, authorize_sources=authorize_sources)
    ids = evidence["attributions"]
    digest = sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    scope = (
        {"member_plan__project_room_id": member.project_room_id}
        if member.project_room_id
        else {"member_plan__project_id": member.project_id}
    )
    chain = PerformanceInput.objects.filter(
        employment=job,
        business_period_start=month,
        business_period_end=end,
        member_plan__scope_code=binding.scope_code,
        member_plan__role_code=member.role_code,
        **scope,
    )
    previous = chain.order_by("-pk").first()
    if previous and chain.exclude(input_key=previous.input_key).exists():
        raise ValidationError("该月存在多条输入链，请先核对。")
    prior = (
        PerformanceItem.objects.filter(performance_input__input_key=previous.input_key)
        .order_by("-revision_no")
        .first()
        if previous
        else None
    )
    current = bool(
        previous
        and previous.source_system_code == "HR"
        and previous.source_reference == digest
        and prior
        and prior.performance_input_id == previous.pk
        and prior.status_code == "CONFIRMED"
    )
    token = sha256(f"{digest}/{previous.pk if previous else 0}/{prior.pk if prior else 0}".encode()).hexdigest()
    if version is None:
        return {
            "amount": str(total),
            "evidence": evidence,
            "version": token,
            "needs_reason": bool(previous and not current),
            "performance_item_id": prior.pk if current else None,
        }
    if current:
        return prior
    if version != token or (previous and (not isinstance(reason, str) or not reason.strip())):
        raise ValidationError("请刷新核对版本，更正原记录须填写原因。")
    key = previous.input_key if previous else f"WB-PAY-{member.pk}-{job.pk}-{month:%Y%m}"
    source = record_performance_input(
        input_key=key,
        employee_id=member.employee_id,
        employment_id=job.pk,
        member_id=member.pk,
        member_plan_id=binding.pk,
        period_month=month,
        business_period_start=month,
        business_period_end=end,
        source_system_code="HR",
        source_record_key=key,
        source_version_key=token,
        source_reference=digest,
        attribution_ids=ids,
        monthly_metric_id=evidence["metric_id"],
        target_id=evidence["target_id"],
        settlement_feedback_id=settlement_id,
        settlement_coverage_note=note,
        supersedes_id=previous.pk if previous else None,
        correction_reason=reason or None,
        confirm=True,
        actor_id=actor,
    )
    result = calculate_performance_result(
        performance_input_id=source.pk,
        supersedes_id=prior.pk if prior else None,
        correction_reason=reason or None,
        actor_id=actor,
    )
    return confirm_performance_result(result.pk, actor_id=actor)
