"""登记、确认和查询实际采用的项目绩效输入版本。"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.hr.models import Employee, Employment, MemberPlan, RecordStatus
from apps.hr.performance_input_models import PerformanceInput, PerformanceInputParticipant, PerformanceInputSource
from apps.hr.services.performance_hours import LIVE_SECONDS, changed_hours_sources, hours_evidence
from apps.hr.services.monthly_roi import changed_monthly_roi_sources, personal_gsv, room_roi_coverage, uses_duty_gsv
from apps.pm.services import duty_gsv
from . import profit_basis
from apps.pm.models import DutyReview
from apps.hr.services.performance import PERSONAL_MONTH_ROI, SCOPE_FIELDS, _definitions, plan_completion_codes
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import MonthlyMetric, MonthlyTarget, PerformanceAttribution, Project, ProjectMember
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from apps.pm.services.metrics import with_current_performance_attribution


CONFIRMED = RecordStatus.CONFIRMED
KIND = PerformanceInputSource.Kind
SOURCE_SYSTEMS = {"MANUAL", "IMPORT", "PM", "HR", "FINANCE"}

# 明确个人与品牌粒度。方案中的通用 gsv 不自动绑定到某一来源。
ATTRIBUTION_FIELDS = {
    "personal_gmv": ("attributed_gmv", "CNY"),
    "personal_gsv": ("attributed_gsv", "CNY"),
    "personal_ad_spend": ("attributed_ad_spend", "CNY"),
    "session_interval_roi": ("roi", "RATIO"),
}
PROJECT_METRIC_FIELDS = {
    "project_gmv": ("total_gmv", "CNY"),
    "project_gsv": ("final_gsv", "CNY"),
    "project_ad_spend": ("total_ad_spend", "CNY"),
}
NO_LIVE_DEPENDENT_METRICS = ("project_gmv", "project_ad_spend")
NO_LIVE_REVIEW_MESSAGE = "采用的月度经营无实播依据已失效，请等待项目重新确认月报后复核。"
LIVE_FACT_REVIEW_MESSAGE = "月报采用的实播依据已有确认更正，请重新核对月度 GMV、消耗。"
PROJECT_TARGET_FIELDS = {
    "target_gsv": ("target_gsv", "CNY"),
    "target_settlement": ("target_settlement", "CNY"),
    "target_roi": ("target_roi", "RATIO"),
}
PROJECT_SETTLEMENT = "project_settlement"
SETTLEMENT_AMOUNTS = {PROJECT_SETTLEMENT: "settlement_amount", "project_net_settlement": "net_settlement_amount"}
SETTLEMENT_COMPLETION = "project_settlement_completion"


def settlement_fields(schema):
    fields=[SETTLEMENT_AMOUNTS[row["code"]] for row in schema if row["code"] in SETTLEMENT_AMOUNTS]
    if any(row["code"]=="personal_settlement" for row in schema) and "settlement_amount" not in fields:
        fields.append("settlement_amount")
    return fields


def performance_settlement_sources(queryset):
    """提供绩效可选的已确认结款；确认收入、到账、退款金额各有独立语义。"""
    return with_current_settlement_feedback(queryset).filter(feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT).filter(
        Q(settlement_amount__isnull=False) | Q(net_settlement_amount__isnull=False))


@dataclass(frozen=True, slots=True)
class ManagedProjectSource:
    """管理项目覆盖区间及候选来源版本。"""

    member_id: int
    covered_from: date
    covered_to: date
    monthly_metric_id: int | None = None
    target_id: int | None = None


def _id(value, field, *, optional=False):
    if optional and value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ValidationError({field: "记录标识不合法。"})
    return value


def _text(value, field, limit=None, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip() or (limit and len(value.strip()) > limit):
        raise ValidationError({field: "请填写符合长度的非空文本。"})
    return value.strip()


def _month(value):
    if type(value) is not date or value.day != 1:
        raise ValidationError({"period_month": "核算月须为当月第一天。"})
    return value


def _period(start, end):
    if type(start) is not date or type(end) is not date or start >= end:
        raise ValidationError({"business_period_end": "截止日须晚于起日，且不包含当日。"})


def _contains(start, end, valid_from, valid_to):
    return valid_from <= start and (valid_to is None or end <= valid_to)


def _project_end(project):
    return project.ends_on + timedelta(days=1) if project.ends_on and project.ends_on < date.max else None


def _employment(employee_id, employment_id, start, end):
    if employment_id is None:
        return
    employment = Employment.objects.filter(pk=employment_id, employee_id=employee_id, status_code=CONFIRMED).first()
    if employment is None or employment.hired_on > start or (
        employment.left_on is not None and employment.left_on < end - timedelta(days=1)
    ):
        raise ValidationError({"employment_id": "业绩发生期间须完整落在该员工的已确认任用内。"})


def _binding(binding_id, version_id, start, end):
    if binding_id is None:
        return None
    binding = MemberPlan.objects.select_related("plan_version", "project_room__project", "project").filter(
        pk=binding_id, status_code=CONFIRMED,
    ).exclude(revisions__status_code=CONFIRMED).first()
    if binding is None or binding.plan_version_id is None or (
        version_id is not None and binding.plan_version_id != version_id
    ):
        raise ValidationError({"member_plan_id": "请选择已有明确版本的已确认适用绑定。"})
    version = binding.plan_version
    snapshot = binding.trial_snapshot
    if (
        version.status_code != CONFIRMED or binding.plan_id != version.plan_id
        or not isinstance(snapshot, dict) or snapshot.get("plan_version_id") != version.pk
        or snapshot.get("configuration_digest") != version.configuration_digest
        or not _contains(start, end, binding.valid_from, binding.valid_to)
        or not _contains(start, end, version.valid_from, version.valid_to)
    ):
        raise ValidationError({"plan_version_id": "方案版本、适用范围和业务期间须一致。"})
    room = binding.project_room
    if room is not None and (
        room.status_code != CONFIRMED or not _contains(start, end, room.valid_from, room.valid_to)
    ):
        raise ValidationError({"member_plan_id": "业务期间须落在已确认的项目直播间关联内。"})
    project = room.project if room is not None else binding.project
    if project is not None and not _contains(start, end, project.starts_on, _project_end(project)):
        raise ValidationError({"member_plan_id": "业务期间须落在品牌项目期间内。"})
    return binding


def _member(binding, member_id, employee_id, start, end):
    if binding.scope_code == MemberPlan.Scope.MANAGED_PROJECTS:
        if binding.manager_employee_id != employee_id or member_id is not None:
            raise ValidationError({"member_id": "所管项目范围须按该管理人员的多项目关系保存。"})
        return None
    if member_id is None:
        return None
    project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
    member = ProjectMember.objects.filter(
        pk=member_id, employee_id=employee_id, role_code=binding.role_code,
        project_id=project_id, project_room_id=binding.project_room_id, status_code=CONFIRMED,
    ).first()
    if member is None or not _contains(start, end, member.valid_from, member.valid_to):
        raise ValidationError({"member_id": "员工、角色、项目或直播间须与已确认且有效的成员关系一致。"})
    return member


def _managed_requests(items):
    if not isinstance(items, (list, tuple)):
        raise ValidationError({"managed_projects": "管理覆盖须以明细列表提交。"})
    requests = []
    for item in items:
        if not isinstance(item, ManagedProjectSource):
            raise ValidationError({"managed_projects": "管理覆盖明细格式不合法。"})
        _id(item.member_id, "managed_project_member_id")
        _period(item.covered_from, item.covered_to)
        _id(item.monthly_metric_id, "monthly_metric_id", optional=True)
        _id(item.target_id, "target_id", optional=True)
        requests.append(item)
    if len({item.member_id for item in requests}) != len(requests):
        raise ValidationError({"managed_projects": "同一项目管理关系不能重复纳入。"})
    return sorted(requests, key=lambda item: item.member_id)


def _newer_confirmed_month_source(model, relation=""):
    return Exists(model.objects.filter(
        project_id=OuterRef(f"{relation}project_id"), period_month=OuterRef(f"{relation}period_month"),
        revision_no__gt=OuterRef(f"{relation}revision_no"), status_code=CONFIRMED,
    ))


def with_current_month_source(queryset):
    """仅保留每品牌、每月的当前确认版本，后续草稿不替代。"""
    return queryset.filter(status_code=CONFIRMED).filter(~_newer_confirmed_month_source(queryset.model))


def _confirmed_month_source(model, source_id, project_id, start, field, *, require_current=False):
    if source_id is None:
        return None
    sources = model.objects.filter(pk=source_id, project_id=project_id, period_month=start.replace(day=1), status_code=CONFIRMED)
    if require_current:
        sources = with_current_month_source(sources)
    result = sources.first()
    if result is None:
        message = "来源版本须属于同一品牌项目及月份，并采用当前确认版本。" if require_current else (
            "来源版本须属于同一品牌项目、来源月份且已经确认。"
        )
        raise ValidationError({field: message})
    return result


def _full_month(start, end):
    return start.day == end.day == 1 and (end - timedelta(days=1)).replace(day=1) == start


def _requires_monthly_personal_coverage(binding, start, end):
    """按实际参与段核全整月双指标、个人 ROI 或自定义方案采用的单项金额。"""
    if binding.scope_code != MemberPlan.Scope.ROOM or not _full_month(start, end):
        return False
    schema = _definitions(binding.plan_version.input_schema, parameter=False)
    personal = {"personal_gsv", "personal_ad_spend"}
    if schema.get(PERSONAL_MONTH_ROI) == (None, "RATIO") or all(schema.get(code) == (None, "CNY") for code in personal):
        return True
    return any(schema.get(code) == (None, "CNY") for code in personal) and hasattr(binding.plan_version, "projectcommissionrule")


def monthly_coverage_issues(coverage, definitions):
    """只使用一项个人指标的方案可在另一项待补时核算，ROI 同时要求分子、分母。"""
    optional = set()
    if PERSONAL_MONTH_ROI not in definitions:
        if "personal_gsv" not in definitions:
            optional.add("MISSING_GSV")
        if "personal_ad_spend" not in definitions:
            optional.add("MISSING_SPEND")
    return [issue for issue in coverage["issues"] if issue["code"] not in optional]


def get_monthly_roi_coverage(*, employment_id, member_plan_id, period_month, attribution_ids=None):
    """只读核对一个业务月、任用及直播间方案；不传版本清单时核对全部当前归因。"""
    start = _month(period_month)
    if start.year == 9999 and start.month == 12:
        raise ValidationError({"period_month": "业务月份超出可核对范围。"})
    end = start + timedelta(days=monthrange(start.year, start.month)[1])
    job = Employment.objects.filter(pk=_id(employment_id, "employment_id"), status_code=CONFIRMED).first()
    if job is None:
        raise ValidationError({"employment_id": "请选择已确认的任用。"})
    binding = MemberPlan.objects.select_related("plan_version", "project_room__project").filter(
        pk=_id(member_plan_id, "member_plan_id"), status_code=CONFIRMED, scope_code=MemberPlan.Scope.ROOM,
    ).exclude(revisions__status_code=CONFIRMED).first()
    if binding is None or binding.project_room_id is None or binding.plan_version_id is None:
        raise ValidationError({"member_plan_id": "请选择当前确认的直播间角色方案绑定。"})
    # 入离职与方案生效在月中时，按该任用及该版本实际可归属的业务日核对。
    lower = max(start, job.hired_on, binding.valid_from, binding.plan_version.valid_from,
                binding.project_room.valid_from, binding.project_room.project.starts_on)
    last = job.left_on + timedelta(days=1) if job.left_on and job.left_on < date.max else end
    upper = min(end, last, binding.valid_to or end, binding.plan_version.valid_to or end,
                binding.project_room.valid_to or end, _project_end(binding.project_room.project) or end)
    if lower >= upper:
        raise ValidationError({"period_month": "该业务月与任用和直播间方案的生效期间没有交集。"})
    _binding(binding.pk, binding.plan_version_id, lower, upper)
    if attribution_ids is not None:
        attribution_ids = _attribution_ids(attribution_ids)
    return {
        "employment_id": job.pk, "employee_id": job.employee_id, "member_plan_id": binding.pk,
        "project_room_id": binding.project_room_id, "role_code": binding.role_code, "period_month": start,
        "covered_from": lower, "covered_to": upper,
        **room_roi_coverage(job.employee_id, binding.project_room_id, binding.role_code, lower, upper, attribution_ids, job.pk),
    }


def _confirmed_project_settlement(source_id, project_id, start, end):
    if source_id is None:
        return None
    message = {"settlement_feedback_id": "请选择同一品牌整月的当前确认结款版本。"}
    if not _full_month(start, end):
        raise ValidationError(message)
    source = performance_settlement_sources(SettlementFeedback.objects.filter(
        pk=source_id, project_id=project_id, business_period_month=start,
    )).first()
    if source is None:
        raise ValidationError(message)
    return source


def _settlement_evidence(source, note, start, end):
    return {
        "unit_code": "CNY", "source_system_code": "FINANCE", "source_kind": KIND.PROJECT_SETTLEMENT,
        "source_version_ids": [source.pk], "financial_record_key": source.financial_record_key,
        "source_revision": source.revision_no, "business_period_month": source.business_period_month.isoformat(),
        "settlement_period_month": source.settlement_period_month.isoformat(),
        "covered_from": start.isoformat(), "covered_to": end.isoformat(), "coverage_note": note,
    }


def _source_line(kind, identity, code=None, unit=None, value=None, **references):
    stable_key = sha256(repr((str(kind), identity, code)).encode("utf-8")).hexdigest()
    return {
        "source_kind_code": kind, "source_usage_key": stable_key,
        "metric_code": code, "unit_code": unit, "adopted_value": value, **references,
    }


def _lock_projects(projects):
    projects.discard(None)
    list(Project.objects.select_for_update().filter(pk__in=projects).order_by("pk").values_list("pk", flat=True))


def lock_performance_input_source_projects(performance_input_ids, *, additional_project_ids=()):
    """按主键锁定已采用的来源及方案绑定项目，随后由调用方锁员工。"""
    projects = set(additional_project_ids)
    input_ids = tuple(performance_input_ids)
    monthly_project_fields = ("monthly_metric__project_id", "target__project_id")
    sources = PerformanceInputSource.objects.filter(performance_input_id__in=input_ids)
    direct = PerformanceInput.objects.filter(pk__in=input_ids)
    for row in sources.values_list("attribution__live_participant__session__project_room__project_id",
                                   "settlement_feedback__project_id", *monthly_project_fields):
        projects.update(row)
    for row in direct.values_list(*monthly_project_fields, "member_plan__project_id", "member_plan__project_room__project_id"):
        projects.update(row)
    _lock_projects(projects)


def _lock_requested_source_projects(
    attribution_ids, monthly_metric_id, target_id, managed_requests, member_plan_id, settlement_feedback_id,
):
    projects = set(PerformanceAttribution.objects.filter(pk__in=attribution_ids).values_list(
        "live_participant__session__project_room__project_id", flat=True,
    ))
    monthly_metric_ids = {monthly_metric_id, *(item.monthly_metric_id for item in managed_requests)} - {None}
    target_ids = {target_id, *(item.target_id for item in managed_requests)} - {None}
    projects.update(MonthlyMetric.objects.filter(pk__in=monthly_metric_ids).values_list("project_id", flat=True))
    projects.update(MonthlyTarget.objects.filter(pk__in=target_ids).values_list("project_id", flat=True))
    if settlement_feedback_id is not None:
        projects.update(SettlementFeedback.objects.filter(pk=settlement_feedback_id).values_list("project_id", flat=True))
    for row in MemberPlan.objects.filter(pk=member_plan_id).values_list("project_id", "project_room__project_id"):
        projects.update(row)
    _lock_projects(projects)


def stale_attribution_ids(attribution_ids):
    """返回已不适用于新采用的归因身份，保留旧输入快照供查询。"""
    selected = set(attribution_ids)
    if not selected:
        return set()
    current = with_current_performance_attribution(PerformanceAttribution.objects.filter(pk__in=selected))
    return selected - set(current.values_list("pk", flat=True))


def stale_month_source_ids(model, source_ids):
    """列出已确认过但已被新确认版本替代的品牌月度来源。"""
    sources = model.objects.filter(pk__in=source_ids, status_code=CONFIRMED)
    return set(sources.filter(_newer_confirmed_month_source(model)).values_list("pk", flat=True))


def stale_settlement_feedback_ids(source_ids):
    """保留曾登记的来源身份，标记当前无法再采用的结款版本。"""
    current = performance_settlement_sources(SettlementFeedback.objects.filter(pk__in=source_ids))
    return set(source_ids) - set(current.values_list("pk", flat=True))


def _monthly_sources_need_review():
    def stale(model, field):
        return Q(**{f"{field}_id__isnull": False}) & (
            ~Q(**{f"{field}__status_code": CONFIRMED}) | _newer_confirmed_month_source(model, f"{field}__")
        )

    return stale(MonthlyMetric, "monthly_metric") | stale(MonthlyTarget, "target")


def _invalidated_rollups_need_review(sources, invalidated):
    # 旧单品牌输入共用消耗列。若只有个人消耗，归因明细有相应来源行。
    personal_ad_spend = sources.filter(source_kind_code=KIND.ATTRIBUTION, metric_code="personal_ad_spend")
    direct_metrics = Q(extra_source_manifest__has_any_keys=NO_LIVE_DEPENDENT_METRICS) | (
        Q(ad_spend_amount__isnull=False) & ~Exists(personal_ad_spend)
    )
    managed_metrics = sources.filter(invalidated, source_kind_code=KIND.PROJECT_METRIC,
                                     metric_code__in=NO_LIVE_DEPENDENT_METRICS)
    return (invalidated & direct_metrics) | Exists(managed_metrics)


def _inputs_needing_source_review():
    sources = PerformanceInputSource.objects.filter(performance_input_id=OuterRef("pk"))
    current = with_current_performance_attribution(PerformanceAttribution.objects.filter(pk=OuterRef("attribution_id")))
    stale_attribution = Q(attribution_id__isnull=False) & ~Exists(current)
    current_settlement = performance_settlement_sources(
        SettlementFeedback.objects.filter(pk=OuterRef("settlement_feedback_id")),
    )
    stale_settlement = Q(settlement_feedback_id__isnull=False) & ~Exists(current_settlement)
    current_duty = duty_gsv.confirmed().filter(pk=OuterRef("duty_decision_id"))
    stale_duty = Q(duty_decision_id__isnull=False) & ~Exists(current_duty)
    # 人工归因已进入工资输入后再补录右栏，两份来源不得在同一参与段继续并用。
    replacement = DutyReview.objects.filter(participant_id=OuterRef("attribution__live_participant_id"),
                                            start_version__metric=duty_gsv.METRIC, end_version__metric=duty_gsv.METRIC)
    replaced_manual = (Q(metric_code="personal_gsv", attribution_id__isnull=False) & Exists(replacement)
                       & ~Exists(PerformanceInputSource.objects.filter(performance_input_id=OuterRef("performance_input_id"),
                                                        metric_code__in=("personal_ad_spend", "session_interval_roi", "personal_gmv"))))
    stale_lines = sources.filter(stale_attribution | stale_settlement | stale_duty | replaced_manual | _monthly_sources_need_review())
    new_binding = MemberPlan.objects.filter(supersedes_id=OuterRef("member_plan_id"), status_code=CONFIRMED)
    invalid_rollup = Q(monthly_metric__no_live_invalidated_at__isnull=False) | Q(
        monthly_metric__live_fact_invalidated_at__isnull=False,
    )
    return profit_basis.with_current_basis(PerformanceInput.objects).filter(
        _monthly_sources_need_review() | _invalidated_rollups_need_review(sources, invalid_rollup)
        | Exists(stale_lines) | Exists(new_binding) | changed_monthly_roi_sources(sources) | changed_hours_sources()
        | profit_basis.stale() | Q(commission_share__run__bases__revision__isnull=False),
    )


def performance_sources_need_review(input_id_field):
    """按输入外键检查实际采用的归因、品牌月度来源、结款和方案绑定。"""
    return Exists(_inputs_needing_source_review().filter(pk=OuterRef(input_id_field)))


def performance_input_sources_need_review(performance_input_id):
    """判断一条已保存输入的实际来源是否需要复核。"""
    return _inputs_needing_source_review().filter(pk=performance_input_id).exists()


def assert_performance_input_sources_current(performance_input_id):
    """校验新采用所依赖的 PM 来源，原确认快照可继续查询。"""
    from apps.pm.models import RoleMonthBasis
    from apps.pm.services.role_month_basis import verify
    from . import commission_work_sources as work
    snapshot = PerformanceInput.objects.filter(pk=performance_input_id).values_list("extra_source_manifest", flat=True).first() or {}
    work_codes = snapshot.keys() & work.SOURCES
    if work_codes:
        record = PerformanceInput.objects.select_related("member").get(pk=performance_input_id)
        _, current = work.collect(work_codes, record.member, record.employment_id, record.business_period_start,
                                  record.business_period_end, record.request_snapshot.get("settlement_feedback_id"),
                                  record.request_snapshot.get("salary_selection"))
        if any(snapshot[code] != current[code] for code in work_codes):
            raise ValidationError("已采用的顶班、项目成员或底薪标准发生变化，请重新核对当月绩效。")
    for basis in RoleMonthBasis.objects.filter(commission_runs__shares__source_id=performance_input_id):
        verify(basis)
    if performance_input_sources_need_review(performance_input_id):
        if PerformanceInput.objects.filter(pk=performance_input_id, member_plan__revisions__status_code=CONFIRMED).exists():
            raise ValidationError("采用的适用方案绑定已有确认更正，请从原绩效输入更正后复核。")
        sources = PerformanceInputSource.objects.filter(performance_input_id=OuterRef("pk"))
        rows = PerformanceInput.objects.filter(pk=performance_input_id)
        if rows.filter(_invalidated_rollups_need_review(
            sources, Q(monthly_metric__live_fact_invalidated_at__isnull=False),
        )).exists():
            raise ValidationError(LIVE_FACT_REVIEW_MESSAGE)
        if rows.filter(_invalidated_rollups_need_review(
            sources, Q(monthly_metric__no_live_invalidated_at__isnull=False),
        )).exists():
            raise ValidationError(NO_LIVE_REVIEW_MESSAGE)
        if rows.filter(changed_monthly_roi_sources(sources)).exists():
            raise ValidationError("整月实播范围或归因版本已变化，请重新核对该任用、房间和角色的全部实播段。")
        if rows.filter(changed_hours_sources()).exists():
            raise ValidationError("时薪采用的实播参与段或任用已变化，请重新核对该月时长。")
        raise ValidationError("采用的项目来源已有确认更正，请从原绩效输入更正后复核。")


def _attribution_ids(ids):
    if not isinstance(ids, (list, tuple)):
        raise ValidationError({"attribution_ids": "归因版本须以列表提交。"})
    unique = sorted(_id(value, "attribution_ids") for value in ids)
    if len(set(unique)) != len(unique):
        raise ValidationError({"attribution_ids": "同一归因版本不能重复提交。"})
    return unique


def _attributions(ids, member, start, end, *, by_business_date=False):
    if not ids:
        return []
    zone = timezone.get_default_timezone()
    first = datetime.combine(start, time.min, tzinfo=zone)
    last = datetime.combine(end, time.min, tzinfo=zone)
    scoped = PerformanceAttribution.objects.filter(
        pk__in=ids, member=member, status_code=CONFIRMED,
        live_participant__member=member, live_participant__employee_id=member.employee_id,
        live_participant__role_code=member.role_code, live_participant__status_code=CONFIRMED,
        live_participant__session__project_room_id=member.project_room_id,
        live_participant__session__status_code=CONFIRMED, session_metric__status_code=CONFIRMED,
    )
    # 整月实播按 PM 业务日归属，月末场次跨零点时仍保留同一参与段。
    if by_business_date:
        scoped = scoped.filter(live_participant__session__business_date__gte=start, live_participant__session__business_date__lt=end)
    else:
        scoped = scoped.filter(session_metric__interval_start_at__gte=first, session_metric__interval_end_at__lte=last)
    rows = list(with_current_performance_attribution(scoped).select_related("session_metric", "live_participant", "gsv_source_capture")
        .order_by("live_participant_id", "session_metric__interval_start_at", "id"))
    if len(rows) != len(ids):
        raise ValidationError({"attribution_ids": "请选择员工、角色、直播间及期间一致的当前确认归因。旧区间或读数更正后须重新采用。"})
    seen = set()
    last_by_participant = {}
    for row in rows:
        participant, metric = row.live_participant, row.session_metric
        stable = (row.live_participant_id, row.metric_key)
        if (
            stable in seen or metric.session_id != participant.session_id or row.metric_key != metric.metric_key
            or participant.left_at is None or metric.interval_start_at < participant.joined_at
            or metric.interval_end_at > participant.left_at
            or (row.live_participant_id in last_by_participant
                and metric.interval_start_at < last_by_participant[row.live_participant_id])
        ):
            raise ValidationError({"attribution_ids": "个人归因区间无效、重叠或重复采用了同一归因的版本。"})
        seen.add(stable)
        last_by_participant[row.live_participant_id] = metric.interval_end_at
    return rows


def _attribution_value(row, code, field):
    if code == "session_interval_roi":
        metric = row.session_metric
        source = metric.calculation_snapshot.get("roi_source")
        if metric.roi is None or not isinstance(source, dict) or not source.get("reference") or (
            source.get("value") != format(metric.roi, ".6f")
        ):
            return None
        return metric.roi
    if code == "personal_gsv":
        return personal_gsv(row)
    return getattr(row, field)


def _managed_windows(binding, employee_id, start, end):
    members = ProjectMember.objects.filter(
        employee_id=employee_id, role_code=binding.role_code, project_room__isnull=True,
        status_code=CONFIRMED, valid_from__lt=end, project__starts_on__lt=end,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start)).filter(
        Q(project__ends_on__isnull=True) | Q(project__ends_on__gte=start),
    ).select_related("project")
    windows = {}
    for member in members:
        covered_from = max(start, member.valid_from, member.project.starts_on)
        covered_to = min(end, member.valid_to or end, _project_end(member.project) or end)
        if covered_from < covered_to:
            windows[member.pk] = (member, (covered_from, covered_to))
    return windows


def _managed_scope(binding, employee_id, start, end, requests, *, uses_metric, uses_target):
    expected = _managed_windows(binding, employee_id, start, end)
    scopes, lines = [], []
    covered_by_project = {}
    for item in requests:
        selected = expected.get(item.member_id)
        if selected is None or (item.covered_from, item.covered_to) != selected[1]:
            raise ValidationError({"managed_projects": "管理覆盖须与已确认管理角色在业务期间内的交集一致。"})
        member = selected[0]
        existing = covered_by_project.setdefault(member.project_id, [])
        if any(item.covered_from < until and since < item.covered_to for since, until in existing):
            raise ValidationError({"managed_projects": "同一品牌项目在重叠期间只能纳入一次。"})
        existing.append((item.covered_from, item.covered_to))
        coverage = {
            "managed_project_member_id": member.pk, "covered_from": item.covered_from, "covered_to": item.covered_to,
        }
        stable = (member.project_id, item.covered_from.isoformat(), item.covered_to.isoformat())
        lines.append(_source_line(KIND.MANAGED_SCOPE, stable, **coverage))
        full_month = _full_month(item.covered_from, item.covered_to)
        metric = _confirmed_month_source(
            MonthlyMetric, item.monthly_metric_id, member.project_id, item.covered_from, "monthly_metric_id",
            require_current=uses_metric and full_month,
        )
        target = _confirmed_month_source(
            MonthlyTarget, item.target_id, member.project_id, item.covered_from, "target_id",
            require_current=uses_target and full_month,
        )
        scopes.append((stable, coverage, metric, target))
    complete = bool(expected) and set(expected) == {item.member_id for item in requests}
    return scopes, lines, complete


def month_source_usage(definitions, *, managed):
    """只有方案实际支持的品牌月度指标，才需要随相应月度来源复核。"""
    def uses(fields):
        return any(code in definitions and definitions[code][1] == unit and (not managed or unit == "CNY")
                   for code, (_, unit) in fields.items())

    return uses(PROJECT_METRIC_FIELDS), uses(PROJECT_TARGET_FIELDS)


def uses_no_live_dependent_metrics(definitions):
    """判断方案是否采用随月报经营覆盖变更的品牌经营字段。"""
    return any(code in definitions and definitions[code][1] == PROJECT_METRIC_FIELDS[code][1]
               for code in NO_LIVE_DEPENDENT_METRICS)


def _month_value(source, code, field, unit, expected_unit, *, managed):
    if code in NO_LIVE_DEPENDENT_METRICS and unit == expected_unit:
        message = None
        if source.live_fact_invalidated_at is not None:
            message = LIVE_FACT_REVIEW_MESSAGE
        elif source.no_live_invalidated_at is not None:
            message = NO_LIVE_REVIEW_MESSAGE
        if message is not None:
            raise ValidationError({"managed_projects" if managed else "monthly_metric_id": message})
    return getattr(source, field)


def _sum_values(values):
    with localcontext() as context:
        context.prec = 40
        result = sum(values, Decimal(0))
    DecimalValidator(22, 6)(result)
    return result


def _take_metrics(definitions, attributions, metric, target, scopes, *, managed, scope_complete, full_month,
                  personal_coverage=None, hours=None, profit=None):
    adopted, manifests, lines, missing = {}, {}, [], []
    source_definitions = definitions.copy()
    seconds = source_definitions.pop(LIVE_SECONDS, None)
    if seconds is not None:
        if not full_month or managed or seconds[1] != "RATIO" or not hours or hours[1] is None:
            missing.append("本人已确认实播参与段及任用归属")
        else:
            adopted[LIVE_SECONDS] = Decimal(hours[1])
            manifests[LIVE_SECONDS] = {
                "unit_code": "RATIO", "source_system_code": "PM", "source_kind": "LIVE_PARTICIPANT",
                "source_version_ids": hours[0], "duration_seconds": hours[1],
            }
    roi = source_definitions.pop(PERSONAL_MONTH_ROI, None)
    if roi is not None:
        # 将分子和分母按归因原单逐行冻结；更正或新增参与段沿用已有整月复核。
        source_definitions.setdefault("personal_gsv", (None, "CNY"))
        source_definitions.setdefault("personal_ad_spend", (None, "CNY"))
    for code, (_, unit) in source_definitions.items():
        if code == profit_basis.CODE:
            if managed or not full_month or unit != "CNY" or profit is None:
                missing.append("本项目已确认的整月计提前利润")
            else:
                adopted[code] = profit_basis.value(profit)
                manifests[code] = {"unit_code": unit, "source_kind": "PROJECT_MONTH_RESULT",
                    "source_system_code": "PM", "source_version_ids": [profit.pk], "revision_no": profit.revision_no}
            continue
        parts = []
        complete = True
        if code in ATTRIBUTION_FIELDS and not managed:
            field, expected_unit = ATTRIBUTION_FIELDS[code]
            source_kind = KIND.ATTRIBUTION
            if code == "session_interval_roi" and len(attributions) != 1:
                # ROI 采用一次确认的经营区间读数，多个区间的比例不能直接汇总。
                missing.append(code)
                continue
            for row in attributions:
                if code == "personal_gsv" and personal_coverage and row.live_participant_id in personal_coverage.get("duty_participant_ids", ()):
                    continue
                value = _attribution_value(row, code, field)
                parts.append((value, row.pk, _source_line(
                    KIND.ATTRIBUTION, (row.live_participant_id, row.metric_key), code, unit, value, attribution_id=row.pk,
                )))
            if code == "personal_gsv" and personal_coverage:
                for decision in personal_coverage.get("duty_gsv", ()):
                    value = Decimal(decision["amount"])
                    parts.append((value, decision["id"], _source_line(
                        KIND.DUTY_GSV, ("duty", decision["participant_id"]), code, unit, value, duty_decision_id=decision["id"])))
        elif code in PROJECT_METRIC_FIELDS or code in PROJECT_TARGET_FIELDS:
            is_metric = code in PROJECT_METRIC_FIELDS
            source_kind = KIND.PROJECT_METRIC if is_metric else KIND.PROJECT_TARGET
            field, expected_unit = (PROJECT_METRIC_FIELDS if is_metric else PROJECT_TARGET_FIELDS)[code]
            if managed:
                # 品牌月值只有覆盖完整月份才可采用，跨品牌比率不自行求和。
                complete = scope_complete and unit == "CNY"
                for stable, coverage, project_metric, project_target in scopes:
                    source = project_metric if is_metric else project_target
                    if source is None or not _full_month(coverage["covered_from"], coverage["covered_to"]):
                        complete = False
                        continue
                    value = _month_value(source, code, field, unit, expected_unit, managed=True)
                    references = {"monthly_metric_id" if is_metric else "target_id": source.pk, **coverage}
                    parts.append((value, source.pk, _source_line(
                        source_kind,
                        stable, code, unit, value, **references,
                    )))
            else:
                source = metric if is_metric else target
                if source is not None and full_month:
                    parts.append((_month_value(source, code, field, unit, expected_unit, managed=False), source.pk, None))
        elif code in SETTLEMENT_AMOUNTS:
            # 结款按品牌整月单独核对覆盖凭据及所选反馈版本。
            continue
        else:
            missing.append(code)
            continue
        if expected_unit != unit:
            missing.append(code)
            continue
        lines.extend(line for value, _, line in parts if value is not None and line is not None)
        if not complete or not parts or any(value is None for value, _, _ in parts):
            missing.append(code)
            continue
        try:
            adopted[code] = _sum_values([value for value, _, _ in parts])
        except ValidationError:
            missing.append(code)
            continue
        manifests[code] = {
            "unit_code": unit, "source_system_code": "PM", "source_kind": source_kind,
            "source_version_ids": [source_id for _, source_id, _ in parts],
        }
        if code == "personal_gsv" and personal_coverage and personal_coverage.get("duty_gsv"):
            manifests[code]["duty_decision_ids"] = [d["id"] for d in personal_coverage["duty_gsv"]]
            manifests[code]["source_version_ids"] = [p[1] for p in parts if p[2]["source_kind_code"] == KIND.ATTRIBUTION]
    if roi is not None:
        if not full_month or roi[1] != "RATIO" or not personal_coverage or personal_coverage["status"] != "COMPLETE":
            missing.append(PERSONAL_MONTH_ROI)
        else:
            adopted[PERSONAL_MONTH_ROI] = Decimal(personal_coverage["roi"])
            manifests[PERSONAL_MONTH_ROI] = {
                "unit_code": "RATIO", "source_kind": KIND.ATTRIBUTION, "source_system_code": "PM",
                "personal_gsv": personal_coverage["personal_gsv"], "personal_ad_spend": personal_coverage["personal_ad_spend"],
                "source_version_ids": personal_coverage["expected_attribution_ids"],
            }
        for code in ("personal_gsv", "personal_ad_spend"):
            if code not in definitions:
                adopted.pop(code, None)
                manifests.pop(code, None)
    return adopted, manifests, lines, missing


def _frozen_values(adopted, manifests):
    columns = {"personal_gmv": "personal_gmv", "personal_gsv": "personal_gsv", PROJECT_SETTLEMENT: "settlement_amount"}
    for candidates, column in (
        (("personal_ad_spend", "project_ad_spend"), "ad_spend_amount"),
        (("target_gsv", "target_settlement"), "target_amount"),
    ):
        present = [code for code in candidates if code in adopted]
        if len(present) == 1:
            columns[present[0]] = column
    extras = {code: format(value, "f") for code, value in adopted.items() if code not in columns}
    return {
        **{columns[code]: value for code, value in adopted.items() if code in columns},
        "extra_values": {code: {"value": value, "unit_code": manifests[code]["unit_code"]} for code, value in extras.items()} or None,
        "extra_source_manifest": {
            code: manifests[code] for code in adopted if code in extras or code in ("project_ad_spend", PROJECT_SETTLEMENT)
        } or None,
    }


def _mark_confirmed(record, actor_id):
    if record.status_code == CONFIRMED:
        return record
    if (
        record.status_code != RecordStatus.DRAFT or record.revisions.exists()
        or record.employment_id is None or record.member_plan_id is None or record.plan_version_id is None
    ):
        raise ValidationError({"performance_input_id": "请选择资料齐全且尚未替代的绩效输入。"})
    assert_performance_input_sources_current(record.pk)
    start, end = record.business_period_start, record.business_period_end
    from .commission_distribution import dates
    from apps.pm.models import RoleMonthBasis
    bases=list(RoleMonthBasis.objects.filter(commission_runs__shares__source=record))
    from .commission_work_sources import SUB
    lower, upper = dates(bases, record.member, start, end, duty_only=set(record.extra_source_manifest or {}) == {SUB})
    _employment(record.employee_id, record.employment_id, lower, upper)
    binding = _binding(record.member_plan_id, record.plan_version_id, lower, upper)
    member = _member(binding, record.member_id, record.employee_id, lower, upper)
    required_settlements = SETTLEMENT_AMOUNTS.keys() & _definitions(binding.plan_version.input_schema, parameter=False)
    if required_settlements:
        lines = list(record.sources.filter(source_kind_code=KIND.PROJECT_SETTLEMENT))
        if (binding.scope_code == MemberPlan.Scope.MANAGED_PROJECTS or not record.request_snapshot.get("settlement_coverage_note")
                or {line.metric_code for line in lines} != required_settlements or len(lines) != len(required_settlements)
                or len({line.settlement_feedback_id for line in lines}) != 1
                or any((line.covered_from, line.covered_to) != (start, end) for line in lines)):
            raise ValidationError("确认前须固定覆盖品牌整月的确认结款来源和说明。")
        project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
        source = _confirmed_project_settlement(lines[0].settlement_feedback_id, project_id, start, end)
        if any(getattr(source, SETTLEMENT_AMOUNTS[line.metric_code]) != line.adopted_value for line in lines):
            raise ValidationError("结款原单与已采用的金额不一致，请重新核对。")
        if SETTLEMENT_COMPLETION in plan_completion_codes(binding.plan_version) and (
            record.target_id is None or record.target.target_settlement is None or record.target.target_settlement <= 0
        ):
            raise ValidationError("品牌结款完成率须采用同月有效且大于零的确认结款目标。")
    if binding.scope_code == MemberPlan.Scope.MANAGED_PROJECTS:
        windows = _managed_windows(binding, record.employee_id, start, end)
        expected = {
            (member_id, *window) for member_id, (_, window) in windows.items()
        }
        frozen = set(record.sources.filter(source_kind_code=KIND.MANAGED_SCOPE).values_list(
            "managed_project_member_id", "covered_from", "covered_to",
        ))
        if not expected or expected != frozen:
            raise ValidationError({"managed_projects": "管理范围已变化，请修订并重新核对覆盖及来源。"})
    elif member is None:
        raise ValidationError({"member_id": "确认前须固定员工的实际项目角色。"})
    # 方案修订仍属于原范围。同一任用和业务期间只允许一条已确认的输入链。
    anchor = SCOPE_FIELDS[binding.scope_code]
    duplicates = PerformanceInput.objects.filter(
        employee_id=record.employee_id, employment_id=record.employment_id, status_code=CONFIRMED,
        business_period_start=start, business_period_end=end, member_plan__scope_code=binding.scope_code,
        member_plan__role_code=binding.role_code, **{f"member_plan__{anchor}": getattr(binding, anchor)},
    ).exclude(input_key=record.input_key)
    if duplicates.exists():
        raise ValidationError({"input_key": "该任用在相同范围、角色和业绩期间已有已确认输入，请从原版本更正。"})
    record.status_code = CONFIRMED
    record.confirmed_at = timezone.now()
    record.confirmed_by_id = actor_id
    record.updated_by_id = actor_id
    record.save(update_fields=["status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"])
    return record


def _check_commission_entry(binding, employment_id, month, commission_run, managed_requests):
    """在项目/员工锁内限制同一项目角色的输入链，旧入口仍可重读既有来源。"""
    from apps.hr.models import CommissionShare, ProjectCommissionRule

    if binding is None:
        if commission_run is not None:
            raise ValidationError("自定义提成必须关联计薪角色。")
        return
    project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
    if commission_run is not None:
        if (
            commission_run.project_id != project_id or commission_run.rule.plan_version_id != binding.plan_version_id
            or commission_run.role_code != binding.role_code or commission_run.period_month != month
            or commission_run.subject not in (0, employment_id)
        ):
            raise ValidationError("提成核算记录与任用、项目角色或月份不匹配。")
        return
    # 旧管理岗可按多项目范围登记，覆盖的品牌同样不能再单独计提一次。
    project_ids = [project_id] if project_id else ProjectMember.objects.filter(
        pk__in=[item.member_id for item in managed_requests]).values("project_id")
    if ProjectCommissionRule.objects.filter(plan_version_id=binding.plan_version_id).exists() or (
        CommissionShare.objects.filter(employment_id=employment_id, run__project_id__in=project_ids,
            run__role_code=binding.role_code, run__period_month=month).exists()
    ):
        raise ValidationError("本项目角色的自定义提成须由月度提成入口统一确认。")


@transaction.atomic
def record_performance_input(
    *, input_key, employee_id, period_month, business_period_start, business_period_end,
    source_system_code, source_record_key, source_version_key, source_line_key="ROOT", source_reference=None,
    source_file_id=None, employment_id=None, member_plan_id=None, plan_version_id=None, member_id=None,
    attribution_ids=(), monthly_metric_id=None, target_id=None, managed_projects=(), supersedes_id=None,
    correction_reason=None, remark=None, confirm=False, actor_id=None,
    settlement_feedback_id=None, settlement_coverage_note=None, commission_run=None, salary_selection=None,
):
    """校验并固定采用的权威版本；资料缺失以待补齐状态保存。"""
    period_month = _month(period_month)
    start, end = business_period_start, business_period_end
    _period(start, end)
    employee_id = _id(employee_id, "employee_id")
    input_key = _text(input_key, "input_key", 64)
    if not isinstance(source_system_code, str) or source_system_code not in SOURCE_SYSTEMS or type(confirm) is not bool:
        raise ValidationError("来源系统或确认参数不合法。")
    origin = {
        "source_system_code": source_system_code,
        "source_record_key": _text(source_record_key, "source_record_key", 128),
        "source_version_key": _text(source_version_key, "source_version_key", 64),
        "source_line_key": _text(source_line_key, "source_line_key", 64),
    }
    candidates = {
        field: _id(value, field, optional=True) for field, value in {
            "employment_id": employment_id, "member_plan_id": member_plan_id, "plan_version_id": plan_version_id,
            "member_id": member_id, "monthly_metric_id": monthly_metric_id, "target_id": target_id,
            "supersedes_id": supersedes_id, "source_file_id": source_file_id,
        }.items()
    }
    attribution_ids = _attribution_ids(attribution_ids)
    managed_requests = _managed_requests(managed_projects)
    settlement_feedback_id = _id(settlement_feedback_id, "settlement_feedback_id", optional=True)
    settlement_coverage_note = _text(settlement_coverage_note, "settlement_coverage_note", 2000, optional=True)
    settlement_requested = settlement_feedback_id is not None or settlement_coverage_note is not None
    correction_reason = _text(correction_reason, "correction_reason", optional=True)
    remark = _text(remark, "remark", optional=True)
    source_reference = _text(source_reference, "source_reference", 255, optional=True)
    requested = {
        **origin, **candidates, "input_key": input_key, "employee_id": employee_id, "period_month": period_month.isoformat(),
        "business_period_start": start.isoformat(), "business_period_end": end.isoformat(), "attribution_ids": attribution_ids,
        "managed_projects": [[item.member_id, item.covered_from.isoformat(), item.covered_to.isoformat(),
                              item.monthly_metric_id, item.target_id] for item in managed_requests],
        "source_reference": source_reference, "correction_reason": correction_reason, "remark": remark,
    }
    if salary_selection is not None:
        requested["salary_selection"] = sorted(salary_selection)
    if settlement_requested:
        requested.update(settlement_feedback_id=settlement_feedback_id, settlement_coverage_note=settlement_coverage_note)
    _lock_requested_source_projects(
        attribution_ids, monthly_metric_id, target_id, managed_requests, member_plan_id, settlement_feedback_id,
    )
    if not Employee.objects.select_for_update().filter(pk=employee_id).exists():
        raise ValidationError({"employee_id": "员工不存在。"})
    origin_records = PerformanceInput.objects.filter(**origin)
    existing = origin_records.first()
    if existing is not None:
        if existing.request_snapshot != requested:
            raise ValidationError({"source_version_key": "此来源版本已登记不同内容，请通过更正提交新版本。"})
        if confirm:
            return _mark_confirmed(existing, actor_id)
        if existing.status_code != CONFIRMED:
            assert_performance_input_sources_current(existing.pk)
        return existing

    chain = PerformanceInput.objects.filter(input_key=input_key)
    previous = chain.order_by("-revision_no").first()
    if (previous.pk if previous is not None else None) != supersedes_id:
        raise ValidationError({"supersedes_id": "请引用该输入的最新版本。"})
    if previous is not None and (
        previous.employee_id != employee_id or previous.period_month != period_month
        or (previous.business_period_start, previous.business_period_end) != (start, end)
        or previous.employment_id not in (None, employment_id) or correction_reason is None
    ):
        raise ValidationError({"supersedes_id": "更正须保留原员工、期间和已明确的任用，并填写原因。"})
    from .commission_distribution import dates, inputs as basis_inputs
    bases=list(commission_run.bases.all()) if commission_run is not None else []
    from . import commission_work_sources as work
    duty_only = commission_run is not None and {s["code"] for s in commission_run.rule.plan_version.input_schema} == {work.SUB}
    lower, upper = dates(bases, ProjectMember.objects.get(pk=member_id), start, end, duty_only=duty_only) if bases or duty_only else (start, end)
    _employment(employee_id, employment_id, lower, upper)
    binding = _binding(member_plan_id, plan_version_id, lower, upper)
    _check_commission_entry(binding, employment_id, period_month, commission_run, managed_requests)
    if previous is not None and previous.member_plan_id is not None and binding is None:
        raise ValidationError({"member_plan_id": "更正须保留原业务范围和角色。"})
    missing = ["任用"] if employment_id is None else []
    member, metric, target, profit = None, None, None, None
    lines, values = [], {}
    hours = None
    if binding is None:
        if settlement_requested:
            raise ValidationError({"settlement_feedback_id": "请选择适用品牌结款的单品牌方案。"})
        missing.append("已确认的方案适用关系")
    else:
        member = _member(binding, member_id, employee_id, lower, upper)
        managed = binding.scope_code == MemberPlan.Scope.MANAGED_PROJECTS
        if (managed and (monthly_metric_id or target_id or attribution_ids)) or (not managed and managed_requests):
            raise ValidationError("来源选项与绩效方案适用范围不一致。")
        if not managed and member is None:
            missing.append("员工的已确认角色")
        if attribution_ids and binding.scope_code != MemberPlan.Scope.ROOM:
            raise ValidationError({"attribution_ids": "个人归因仅用于直播间角色。"})
        if previous is not None and previous.member_plan_id is not None:
            old = previous.member_plan
            if (old.scope_code, old.project_room_id, old.project_id, old.role_code) != (
                binding.scope_code, binding.project_room_id, binding.project_id, binding.role_code,
            ):
                raise ValidationError({"member_plan_id": "更正须保留原业务范围和角色。"})
        scopes, attributions, scope_complete = [], [], True
        coverage = None
        definitions = _definitions(binding.plan_version.input_schema, parameter=False)
        approved,basis_manifests=basis_inputs(bases,employee_id,definitions)
        work_codes = work.SOURCES & definitions.keys()
        if work_codes and (commission_run is None or member is None or managed or not _full_month(start, end)):
            raise ValidationError("顶班时长和项目底薪须按已发布的品牌岗位方案整月核对。")
        additional, origins = work.collect(work_codes, member, employment_id, start, end, settlement_feedback_id, salary_selection)
        approved.update(additional)
        basis_manifests.update(origins)
        definitions={k:v for k,v in definitions.items() if k not in approved}
        uses_settlement = definitions.keys() & SETTLEMENT_AMOUNTS.keys()
        if (settlement_requested or uses_settlement) and (managed or (not uses_settlement and "personal_settlement" not in approved)):
            raise ValidationError({"settlement_feedback_id": "请选择适用品牌结款的单品牌方案。"})
        uses_metric, uses_target = month_source_usage(definitions, managed=managed)
        full_month = _full_month(start, end)
        if managed:
            scopes, lines, scope_complete = _managed_scope(
                binding, employee_id, start, end, managed_requests, uses_metric=uses_metric, uses_target=uses_target,
            )
            if not scope_complete:
                missing.append("已确认的管理项目覆盖")
        else:
            project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
            metric = _confirmed_month_source(
                MonthlyMetric, monthly_metric_id, project_id, start, "monthly_metric_id", require_current=uses_metric and full_month,
            )
            target = _confirmed_month_source(
                MonthlyTarget, target_id, project_id, start, "target_id", require_current=uses_target and full_month,
            )
            if member is not None:
                if LIVE_SECONDS in definitions and full_month and binding.project_room_id and employment_id:
                    hours = hours_evidence(member, employment_id, start, end)
                monthly_personal = bool(definitions.keys() & (ATTRIBUTION_FIELDS.keys() | {PERSONAL_MONTH_ROI})) and (
                    _requires_monthly_personal_coverage(binding, start, end))
                from .project_role_plans import TEMPLATE as paid_template
                role_month = full_month and (binding.trial_snapshot or {}).get("template") == paid_template
                attributions = _attributions(attribution_ids, member, start, end, by_business_date=monthly_personal or role_month)
                # 旧方案仅采用手选归因时仍沿用原选项；右栏正式来源按整月实际段复算。
                has_duty = uses_duty_gsv(definitions) and full_month and binding.project_room_id and DutyReview.objects.filter(
                    participant__member_id=member.pk, participant__session__business_date__gte=start,
                    participant__session__business_date__lt=end, start_version__metric=duty_gsv.METRIC,
                    end_version__metric=duty_gsv.METRIC).exists()
                if monthly_personal or has_duty:
                    coverage = room_roi_coverage(employee_id, binding.project_room_id, binding.role_code, start, end,
                                                 attribution_ids, employment_id, use_duty=uses_duty_gsv(definitions))
                    issues = monthly_coverage_issues(coverage, definitions)
                    if issues:
                        missing.append("整月实播范围待核：" + issues[0]["message"])
        if profit_basis.CODE in definitions and member is not None and not managed and full_month:
            profit = profit_basis.confirmed(member.project_id, start)
        adopted, manifests, numeric_lines, missing_metrics = _take_metrics(
            definitions, attributions, metric, target, scopes, managed=managed, scope_complete=scope_complete,
            full_month=full_month, personal_coverage=coverage, hours=hours, profit=profit,
        )
        if coverage is not None and coverage["issues"]:
            # 已选来源行仍可逐条回查，只有该指标已核全时才能写入月合计。
            for code in ("personal_gsv", "personal_ad_spend"):
                if code in definitions and coverage[code] is None:
                    adopted.pop(code, None)
                    manifests.pop(code, None)
                    if code not in missing_metrics:
                        missing_metrics.append(code)
        if uses_settlement:
            settlement = _confirmed_project_settlement(settlement_feedback_id, project_id, start, end)
            for code in sorted(uses_settlement):
                value = getattr(settlement, SETTLEMENT_AMOUNTS[code], None)
                if value is None or not settlement_coverage_note or definitions[code][1] != "CNY":
                    label = "品牌整月确认结款" if code == PROJECT_SETTLEMENT else "财务原单确认净结款"
                    missing.append(label + "及覆盖说明")
                    continue
                adopted[code] = value
                manifests[code] = {**_settlement_evidence(settlement, settlement_coverage_note, start, end),
                                   "source_field": SETTLEMENT_AMOUNTS[code]}
                lines.append(_source_line(
                    KIND.PROJECT_SETTLEMENT, ("whole_month",), code, "CNY", value,
                    settlement_feedback_id=settlement.pk, covered_from=start, covered_to=end,
                ))
            if SETTLEMENT_COMPLETION in plan_completion_codes(binding.plan_version) and (
                target is None or target.target_settlement is None or target.target_settlement <= 0
            ):
                adopted.pop("target_settlement", None)
                manifests.pop("target_settlement", None)
                missing.append("同月大于零的确认结款目标")
        adopted.update(approved)
        manifests.update(basis_manifests)
        values = _frozen_values(adopted, manifests)
        lines.extend(numeric_lines)
        missing.extend(missing_metrics)
        # 来源主表外键只记录方案采用的版本，未采用的候选保留在登记快照中。
        if not adopted.keys() & PROJECT_METRIC_FIELDS.keys():
            metric = None
        if not adopted.keys() & PROJECT_TARGET_FIELDS.keys():
            target = None

    record = PerformanceInput(
        **origin, **values, input_key=input_key, employee_id=employee_id, employment_id=employment_id,
        period_month=period_month, business_period_start=start, business_period_end=end,
        revision_no=previous.revision_no + 1 if previous is not None else 1, supersedes=previous,
        member=member, member_plan=binding, plan_version_id=binding.plan_version_id if binding is not None else None,
        monthly_metric=metric, target=target, profit_basis_result=profit, source_reference=source_reference, source_file_id=source_file_id,
        request_snapshot=requested, incomplete_reason="、".join(missing) or None, remark=remark,
        status_code=RecordStatus.INCOMPLETE if missing else RecordStatus.DRAFT,
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    record.full_clean(validate_constraints=False)
    try:
        with transaction.atomic():
            record.save(force_insert=True)
    except IntegrityError as exc:
        if origin_records.exists() or chain.exists():
            raise ValidationError({"input_key": "来源或输入版本已被登记，请重新核对。"}) from exc
        raise
    PerformanceInputSource.objects.bulk_create([
        PerformanceInputSource(performance_input=record, line_no=index, **line)
        for index, line in enumerate(lines, start=1)
    ])
    if hours and hours[1] is not None:
        PerformanceInputParticipant.objects.bulk_create([
            PerformanceInputParticipant(performance_input=record, participant_id=pk) for pk in hours[0]
        ])
    return _mark_confirmed(record, actor_id) if confirm else record


@transaction.atomic
def confirm_performance_input(performance_input_id, *, actor_id=None):
    """确认完整来源，重送不变更采用值及确认时刻。"""
    record_id = _id(performance_input_id, "performance_input_id")
    employee_id = PerformanceInput.objects.filter(pk=record_id).values_list("employee_id", flat=True).first()
    if employee_id is None:
        raise ValidationError({"performance_input_id": "绩效输入不存在。"})
    lock_performance_input_source_projects([record_id])
    Employee.objects.select_for_update().get(pk=employee_id)
    return _mark_confirmed(PerformanceInput.objects.get(pk=record_id), actor_id)


def list_performance_inputs(*, period_month, employee_id=None, employment_id=None):
    """按核算月和任选的员工、任用条件查询具体输入版本。"""
    inputs = PerformanceInput.objects.filter(period_month=_month(period_month))
    for field, value in (("employee_id", employee_id), ("employment_id", employment_id)):
        if value is not None:
            inputs = inputs.filter(**{field: _id(value, field)})
    return inputs.select_related("member_plan", "plan_version", "employment").prefetch_related("sources").order_by(
        "employee_id", "input_key", "-revision_no",
    )
