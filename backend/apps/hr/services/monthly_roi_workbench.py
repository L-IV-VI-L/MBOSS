"""按已确认的直播间成员办理整月绩效确认与更正。"""

from calendar import monthrange
from datetime import timedelta
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.hr.models import Employee, Employment, MemberPlan, RecordStatus
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.performance_inputs import (
    _attributions, _definitions, _take_metrics, get_monthly_roi_coverage, month_source_usage, record_performance_input,
    with_current_month_source,
)
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.pm.models import MonthlyMetric, MonthlyTarget, Project


PERSONAL = {"personal_gsv", "personal_ad_spend"}


def month_end(month):
    """取得排他的月份终点，拒绝数据库日期上限外的月份。"""
    if month.year == 9999 and month.month == 12:
        raise ValidationError("业务月份超出可核对范围。")
    return month + timedelta(days=monthrange(month.year, month.month)[1])


def member_options(member, month):
    """只提供本成员所属员工的任用、同一房间与角色有效的整月绩效方案。"""
    end = month_end(month)
    if member.valid_from >= end or (member.valid_to is not None and member.valid_to <= month):
        return {"employments": [], "plans": []}
    jobs = Employment.objects.filter(employee_id=member.employee_id, status_code=RecordStatus.CONFIRMED,
                                     hired_on__lt=end).filter(Q(left_on__isnull=True) | Q(left_on__gte=month))
    bindings = MemberPlan.objects.filter(
        scope_code=MemberPlan.Scope.ROOM, project_room_id=member.project_room_id, role_code=member.role_code,
        valid_from__lt=end, status_code=RecordStatus.CONFIRMED, plan_version__status_code=RecordStatus.CONFIRMED,
        plan_version__projectcommissionrule__isnull=True,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=month)).exclude(
        revisions__status_code=RecordStatus.CONFIRMED,
    ).select_related("plan", "plan_version").order_by("valid_from", "pk")
    plans = []
    from .project_role_plans import TEMPLATE as paid_template
    for binding in bindings:
        if (binding.trial_snapshot or {}).get("template") == paid_template:
            continue
        schema = {item["code"]: item["unit_code"] for item in binding.plan_version.input_schema}
        if all(schema.get(code) == "CNY" for code in PERSONAL):
            plans.append({"id": binding.pk, "name": binding.plan.name, "version": binding.plan_version_id})
    return {
        "employments": [{"id": job.pk, "number": job.employee_no, "from": job.hired_on, "to": job.left_on}
                        for job in jobs.order_by("hired_on", "pk")],
        "plans": plans,
    }


def review_member_month(member, month, job_id, plan_id):
    """生成经办人所见的来源版本与原结果，供确认时逐项比对。"""
    options = member_options(member, month)
    if job_id not in {r["id"] for r in options["employments"]} or plan_id not in {r["id"] for r in options["plans"]}:
        raise ValidationError("所选任用或方案不适用于该成员。")
    coverage = get_monthly_roi_coverage(employment_id=job_id, member_plan_id=plan_id, period_month=month)
    end = month_end(month)
    if any(p["member_id"] != member.pk for p in coverage["participants"]):
        coverage["issues"].append({"code": "MEMBER_COVERAGE", "participant_id": None, "attribution_id": None,
                                   "message": "本月存在其他物理成员关系的参与段，请先核对成员版本。"})
        coverage.update(status="INCOMPLETE", roi=None)
    if coverage["covered_from"] != month or coverage["covered_to"] != end or member.valid_from > month or (
        member.valid_to and member.valid_to < end
    ):
        coverage["issues"].append({"code": "PARTIAL_PERIOD", "participant_id": None, "attribution_id": None,
                                   "message": "任用、成员或方案只覆盖部分月份，需按实际生效期间单独办理。"})
        coverage.update(status="INCOMPLETE", roi=None)
    chain = PerformanceInput.objects.filter(
        employment_id=job_id, business_period_start=month, business_period_end=end,
        member_plan__scope_code=MemberPlan.Scope.ROOM, member_plan__role_code=member.role_code,
        member_plan__project_room_id=member.project_room_id,
    ).order_by("-pk")
    latest = chain.first()
    if latest and chain.exclude(input_key=latest.input_key).exists():
        coverage["issues"].append({"code": "MULTIPLE_INPUT_CHAINS", "participant_id": None, "attribution_id": None,
                                   "message": "该期间有多条绩效输入链，请先核对既有来源。"})
        coverage.update(status="INCOMPLETE", roi=None)
    result = PerformanceItem.objects.filter(performance_input__input_key=latest.input_key).order_by("-revision_no").first() if latest else None
    source_ids = coverage["expected_attribution_ids"]
    binding = MemberPlan.objects.select_related("plan_version").get(pk=plan_id)
    definitions = _definitions(binding.plan_version.input_schema, parameter=False)
    coverage.update(plan_inputs=[], monthly_metric_id=None, target_id=None)
    if set(definitions) - PERSONAL and coverage["status"] == "COMPLETE":
        # 已声明的品牌月报与目标只采用该项目、同月的唯一当前确认版本，同时展示其数值与依据。
        uses_metric, uses_target = month_source_usage(definitions, managed=False)
        lookup = {"project_id": member.project_id, "period_month": month}
        metric = with_current_month_source(MonthlyMetric.objects.filter(**lookup)).first() if uses_metric else None
        target = with_current_month_source(MonthlyTarget.objects.filter(**lookup)).first() if uses_target else None
        rows = _attributions(source_ids, member, month, end, by_business_date=True)
        try:
            amounts, manifests, _, missing = _take_metrics(definitions, rows, metric, target, [],
                                                           managed=False, scope_complete=True, full_month=True)
        except ValidationError:
            amounts, manifests, missing = {}, {}, sorted(set(definitions) - PERSONAL)
        for code in sorted(set(definitions) - PERSONAL):
            if code in amounts:
                coverage["plan_inputs"].append({"code": code, "value": format(amounts[code], "f"), **manifests[code]})
            elif code not in missing:
                missing.append(code)
        if missing:
            coverage["issues"].append({"code": "PLAN_INPUTS", "participant_id": None, "attribution_id": None,
                                       "message": "方案还需核对其他来源：" + "、".join(missing)})
            coverage["status"] = "INCOMPLETE"
        coverage.update(monthly_metric_id=metric.pk if metric else None, target_id=target.pk if target else None)
    current = bool(latest and latest.status_code == RecordStatus.CONFIRMED and latest.member_plan_id == plan_id
                   and latest.request_snapshot.get("attribution_ids") == source_ids and latest.member_id == member.pk
                   and latest.monthly_metric_id == coverage["monthly_metric_id"] and latest.target_id == coverage["target_id"]
                   and coverage["status"] == "COMPLETE")
    history = []
    for old in chain[:20]:
        history.append({"input_id": old.pk, "revision": old.revision_no, "status": old.status_code,
                        "attribution_ids": old.request_snapshot.get("attribution_ids", [])})
    segments = [(r["participant_id"], r["participant_revision"], r["session_id"], r["session_revision"]) for r in coverage["participants"]]
    digest = sha256(json.dumps([member.pk, month.isoformat(), job_id, plan_id, segments, source_ids, coverage["monthly_metric_id"],
                                coverage["target_id"], latest.pk if latest else None,
                                result.pk if result else None, result.status_code if result else None]).encode()).hexdigest()
    coverage.update(
        history=history, input_id=latest.pk if latest else None, result_id=result.pk if result else None,
        result_status=result.status_code if result else None, version=digest,
        adopted=current and result is not None and result.performance_input_id == latest.pk and result.status_code == RecordStatus.CONFIRMED,
    )
    return coverage, latest, result, current


@transaction.atomic
def confirm_member_month(member, month, job_id, plan_id, version, reason, actor_id):
    """在与实播确认相同的项目锁下重算；绩效输入与结果整笔确认，重送保留原版本。"""
    Project.objects.select_for_update().get(pk=member.project_id)
    Employee.objects.select_for_update().get(pk=member.employee_id)
    review, previous, prior_result, current = review_member_month(member, month, job_id, plan_id)
    if review["status"] != "COMPLETE":
        raise ValidationError("整月来源未齐或无可计算的个人 ROI。")
    if version != review["version"]:
        if (review["adopted"] and previous.source_system_code == "HR" and previous.source_version_key == version
            and (previous.request_snapshot.get("correction_reason") or "") == reason):
            return prior_result
        raise ValidationError("来源或既有结果已变化，请刷新后重新核对。")
    if review["adopted"]:
        return prior_result
    if previous and not current and not reason:
        raise ValidationError("修订既有整月绩效需说明更正原因。")
    source = previous
    if not current:
        identity = previous.input_key if previous else f"WB-ROI-{job_id}-{member.project_room_id}-{member.role_code}-{month:%Y%m}"
        source = record_performance_input(
            input_key=identity, employee_id=member.employee_id, employment_id=job_id, member_id=member.pk,
            member_plan_id=plan_id, period_month=month, business_period_start=month, business_period_end=month_end(month),
            source_system_code="HR", source_record_key=identity, source_version_key=version,
            attribution_ids=review["expected_attribution_ids"], supersedes_id=previous.pk if previous else None,
            monthly_metric_id=review["monthly_metric_id"], target_id=review["target_id"],
            correction_reason=reason or None, confirm=True, actor_id=actor_id,
        )
    result = calculate_performance_result(
        performance_input_id=source.pk, supersedes_id=prior_result.pk if prior_result else None,
        correction_reason=reason or None, actor_id=actor_id,
    )
    return confirm_performance_result(result.pk, actor_id=actor_id)
