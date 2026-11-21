"""隔离预览中选择、登记及核对真实的绩效输入来源。"""

from datetime import date, datetime, time, timedelta

from django.db.models import Exists, OuterRef, Prefetch, Q
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.hr.models import Employee, Employment, MemberPlan, RecordStatus
from apps.hr.performance_input_models import PerformanceInput, PerformanceInputSource
from apps.hr.services.performance import plan_completion_codes
from apps.hr.services.performance_inputs import (
    NO_LIVE_DEPENDENT_METRICS, PROJECT_SETTLEMENT, SETTLEMENT_COMPLETION, ManagedProjectSource, _full_month,
    _managed_windows, confirm_performance_input, month_source_usage, performance_settlement_sources,
    record_performance_input, stale_attribution_ids, stale_month_source_ids, stale_settlement_feedback_ids,
    uses_no_live_dependent_metrics, with_current_month_source,
)
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import MonthlyMetric, MonthlyTarget, PerformanceAttribution, ProjectMember
from apps.pm.services.metrics import with_current_performance_attribution
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint,
)


CONFIRMED = RecordStatus.CONFIRMED
MAX_SOURCES = 50
ROLE_LABELS = {"HOST": "主播", "CONTROL": "场控", "CONTENT": "内容", "OPERATOR": "运营", "PM": "项目负责人",
               "MANAGER": "部门经理", "GENERAL_MANAGER": "总经理", "DEPUTY_GENERAL_MANAGER": "副总经理"}


def _optional_id(payload, field):
    return _id(payload[field]) if field in payload else None


def _query_id(query, field):
    if field not in query:
        return None
    try:
        return _id(int(query[field]))
    except ValueError:
        raise PreviewRequestError(400) from None


def _period(query):
    start, end = (_date(query.get(field)) for field in ("business_period_start", "business_period_end"))
    if end <= start:
        raise PreviewRequestError(400)
    return start, end


def _covers(queryset, start, end):
    return queryset.filter(valid_from__lte=start).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=end))


def _binding_label(binding):
    role = ROLE_LABELS.get(binding.role_code, binding.role_code)
    if binding.project_room_id:
        room = binding.project_room
        scope = f"{room.project.name} · {room.room.name}"
    elif binding.project_id:
        scope = binding.project.name
    else:
        scope = "所管品牌项目"
    return f"{scope} · {role} · {binding.plan.name} V{binding.plan_version.version_no}"


def _binding_option(binding):
    return {"id": binding.pk, "label": _binding_label(binding), "scope": binding.scope_code,
            "plan_version_id": binding.plan_version_id, "inputs": binding.plan_version.input_schema}


def _version_label(row, fields):
    values = [f"{label} {amount}" for label, value in fields if (amount := _decimal_text(value)) is not None]
    return f"{row.period_month:%Y-%m} · V{row.revision_no} · {' · '.join(values) or '指标待补齐'}"


def _source_options(metrics, targets, *, needs_monthly_rollup):
    choices = []
    no_live_review = live_fact_review = False
    for row in metrics[:MAX_ROWS]:
        values = [("GSV", row.final_gsv)]
        no_live_invalid = row.no_live_invalidated_at is not None
        live_fact_invalid = row.live_fact_invalidated_at is not None
        invalidated = no_live_invalid or live_fact_invalid
        if not invalidated:
            values.extend((("GMV", row.total_gmv), ("消耗", row.total_ad_spend)))
        elif needs_monthly_rollup:
            no_live_review |= no_live_invalid
            live_fact_review |= live_fact_invalid
            continue
        label = _version_label(row, values)
        if invalidated:
            label += " · GMV、消耗待复核"
        choices.append({"id": row.pk, "label": label})
    return {
        "monthly_metrics": choices,
        "monthly_metric_requires_no_live_review": no_live_review,
        "monthly_metric_requires_live_fact_review": live_fact_review,
        "targets": [{"id": row.pk, "label": _version_label(row, (
            ("GSV", row.target_gsv), ("结款", row.target_settlement), ("ROI", row.target_roi),
        ))} for row in targets[:MAX_ROWS]],
    }


def _source_versions(model, project_months):
    scope = Q(pk__in=[])
    for project_id, month in project_months:
        scope |= Q(project_id=project_id, period_month=month)
    grouped = {}
    for row in with_current_month_source(model.objects.filter(scope)).order_by("id"):
        grouped.setdefault((row.project_id, row.period_month), []).append(row)
    return grouped


@preview_endpoint("GET")
def options(request):
    query = _query(request, {"business_period_start", "business_period_end", "employee_id", "member_plan_id", "member_id"})
    start, end = _period(query)
    employee_id = _query_id(query, "employee_id")
    binding_id = _query_id(query, "member_plan_id")
    member_id = _query_id(query, "member_id")
    employees = Employee.objects.order_by("full_name", "id")[:MAX_ROWS]
    context = {"employees": [{"id": row.pk, "label": row.full_name} for row in employees], "employments": [],
               "bindings": [], "members": [], "attributions": [], "managed_projects": [], "monthly_metrics": [], "targets": [],
               "settlement_feedbacks": [], "monthly_metric_requires_no_live_review": False,
               "monthly_metric_requires_live_fact_review": False}
    if employee_id is None:
        return JsonResponse(context)

    employments = Employment.objects.filter(employee_id=employee_id, status_code=CONFIRMED, hired_on__lte=start)
    employments = employments.filter(Q(left_on__isnull=True) | Q(left_on__gte=end - timedelta(days=1)))
    context["employments"] = [{"id": row.pk, "label": f"{row.employee_no} · {row.hired_on} 至 {row.left_on or '在职'}"}
                              for row in employments.order_by("-hired_on", "id")[:MAX_ROWS]]
    memberships = list(_covers(ProjectMember.objects.filter(employee_id=employee_id, status_code=CONFIRMED), start, end)
                       .select_related("project", "project_room__room").order_by("id")[:MAX_ROWS])
    scope = Q(scope_code=MemberPlan.Scope.MANAGED_PROJECTS, manager_employee_id=employee_id)
    for member in memberships:
        if member.project_room_id:
            scope |= Q(scope_code=MemberPlan.Scope.ROOM, project_room_id=member.project_room_id, role_code=member.role_code)
        else:
            scope |= Q(scope_code=MemberPlan.Scope.PROJECT, project_id=member.project_id, role_code=member.role_code)
    bindings = _covers(MemberPlan.objects.filter(scope, status_code=CONFIRMED, plan_version__status_code=CONFIRMED), start, end)
    bindings = bindings.exclude(revisions__status_code=CONFIRMED).select_related(
        "project", "project_room__project", "project_room__room", "plan", "plan_version",
    )
    available = list(bindings.order_by("scope_code", "-revision_no", "id")[:MAX_ROWS])
    context["bindings"] = [_binding_option(row) for row in available]
    binding = next((row for row in available if row.pk == binding_id), None)
    if binding is None:
        return JsonResponse(context)
    definitions = {item["code"]: (None, item["unit_code"]) for item in binding.plan_version.input_schema}
    needs_monthly_rollup = uses_no_live_dependent_metrics(definitions)

    if binding.scope_code == MemberPlan.Scope.MANAGED_PROJECTS:
        windows = _managed_windows(binding, employee_id, start, end)
        selected = list(windows.values())[:MAX_SOURCES]
        keys = {(member.project_id, since.replace(day=1)) for member, (since, _) in selected}
        metrics, targets = _source_versions(MonthlyMetric, keys), _source_versions(MonthlyTarget, keys)
        for member, (since, until) in selected:
            key = (member.project_id, since.replace(day=1))
            context["managed_projects"].append({
                "id": member.pk, "label": member.project.name, "covered_from": since, "covered_to": until,
                **_source_options(metrics.get(key, []), targets.get(key, []),
                                  needs_monthly_rollup=needs_monthly_rollup and _full_month(since, until)),
            })
        return JsonResponse(context)

    project_id = binding.project_room.project_id if binding.project_room_id else binding.project_id
    matching = [member for member in memberships if (member.project_id, member.project_room_id, member.role_code) ==
                (project_id, binding.project_room_id, binding.role_code)]
    context["members"] = [{"id": member.pk, "label": member.role_name_snapshot} for member in matching]
    month = start.replace(day=1)
    metrics = with_current_month_source(MonthlyMetric.objects.filter(project_id=project_id, period_month=month))
    targets = with_current_month_source(MonthlyTarget.objects.filter(project_id=project_id, period_month=month))
    full_month = _full_month(start, end)
    if binding.scope_code == MemberPlan.Scope.PROJECT and PROJECT_SETTLEMENT in definitions and full_month:
        if SETTLEMENT_COMPLETION in plan_completion_codes(binding.plan_version):
            targets = targets.filter(target_settlement__gt=0)
        settlements = performance_settlement_sources(SettlementFeedback.objects.filter(
            project_id=project_id, business_period_month=month,
        )).order_by("financial_record_key", "id")
        context["settlement_feedbacks"] = [{
            "id": row.pk, "label": (
                f"单据 {row.financial_record_key} · 业务月 {row.business_period_month:%Y-%m} · "
                f"结算月 {row.settlement_period_month:%Y-%m} · V{row.revision_no} · "
                f"确认结款 {_decimal_text(row.settlement_amount)} 元"
            ),
        } for row in settlements[:MAX_ROWS]]
    context.update(_source_options(metrics, targets, needs_monthly_rollup=needs_monthly_rollup and full_month))
    if binding.scope_code == MemberPlan.Scope.ROOM and any(member.pk == member_id for member in matching):
        zone = timezone.get_default_timezone()
        requires_roi = any(item["code"] == "session_interval_roi" for item in binding.plan_version.input_schema)
        scoped = PerformanceAttribution.objects.filter(
            member_id=member_id, status_code=CONFIRMED,
            session_metric__interval_start_at__gte=datetime.combine(start, time.min, tzinfo=zone),
            session_metric__interval_end_at__lte=datetime.combine(end, time.min, tzinfo=zone),
        )
        rows = with_current_performance_attribution(scoped).select_related("session_metric").order_by(
            "session_metric__interval_start_at", "-revision_no", "id",
        )[:MAX_ROWS]
        context["attributions"] = [{
            "id": row.pk,
            "label": f"{timezone.localtime(row.session_metric.interval_start_at):%m-%d %H:%M} · V{row.revision_no} · "
                     f"个人 GSV {_decimal_text(row.attributed_gsv) or '待补齐'} · GMV {_decimal_text(row.attributed_gmv) or '待补齐'}"
                     + (f" · 区间 ROI {_decimal_text(row.session_metric.roi) or '待补齐'}" if requires_roi else ""),
        } for row in rows]
    return JsonResponse(context)


def _source_payload(line):
    settlement = line.settlement_feedback
    source = line.attribution or line.monthly_metric or line.target or settlement
    return {
        "id": line.pk, "kind": line.source_kind_code, "metric_code": line.metric_code, "unit_code": line.unit_code,
        "adopted_value": _decimal_text(line.adopted_value), "covered_from": line.covered_from, "covered_to": line.covered_to,
        "project_name": (settlement.project.name if settlement else
                         line.managed_project_member.project.name if line.managed_project_member_id else None),
        "source_id": source.pk if source else None, "source_revision": source.revision_no if source else None,
        **({
            "business_period_month": settlement.business_period_month, "settlement_period_month": settlement.settlement_period_month,
            "financial_record_key": settlement.financial_record_key,
        } if settlement else {}),
    }


def _stale_selected_attributions(selected):
    known = PerformanceAttribution.objects.filter(pk__in=selected, status_code=CONFIRMED).values_list("pk", flat=True)
    return stale_attribution_ids(known)


def _selected_sources(record):
    attribution_ids = set(record.request_snapshot.get("attribution_ids", ()))
    metric_ids, target_ids = {record.monthly_metric_id}, {record.target_id}
    rollup_metric_ids, settlement_ids = set(), {record.request_snapshot.get("settlement_feedback_id")}
    personal_ad_spend = False
    for line in record.sources.all():
        attribution_ids.add(line.attribution_id)
        metric_ids.add(line.monthly_metric_id)
        target_ids.add(line.target_id)
        settlement_ids.add(line.settlement_feedback_id)
        if line.source_kind_code == PerformanceInputSource.Kind.PROJECT_METRIC and line.metric_code in NO_LIVE_DEPENDENT_METRICS:
            rollup_metric_ids.add(line.monthly_metric_id)
        if line.source_kind_code == PerformanceInputSource.Kind.ATTRIBUTION and line.metric_code == "personal_ad_spend":
            personal_ad_spend = True
    direct_metrics = set(record.extra_source_manifest or {}) & set(NO_LIVE_DEPENDENT_METRICS)
    if record.monthly_metric_id is not None and (direct_metrics or (record.ad_spend_amount is not None and not personal_ad_spend)):
        rollup_metric_ids.add(record.monthly_metric_id)
    adopted_rollup_ids = rollup_metric_ids.copy()
    if record.member_plan_id:
        managed = record.member_plan.scope_code == MemberPlan.Scope.MANAGED_PROJECTS
        definitions = {item["code"]: (None, item["unit_code"]) for item in record.member_plan.plan_version.input_schema}
        uses_metric, uses_target = month_source_usage(definitions, managed=managed)
        needs_monthly_rollup = uses_no_live_dependent_metrics(definitions)
        request = record.request_snapshot
        if managed:
            for _, start, end, metric_id, target_id in request.get("managed_projects", ()):
                if _full_month(date.fromisoformat(start), date.fromisoformat(end)):
                    if uses_metric:
                        metric_ids.add(metric_id)
                    if needs_monthly_rollup:
                        rollup_metric_ids.add(metric_id)
                    if uses_target:
                        target_ids.add(target_id)
        elif _full_month(record.business_period_start, record.business_period_end):
            if uses_metric:
                metric_ids.add(request.get("monthly_metric_id"))
            if needs_monthly_rollup:
                rollup_metric_ids.update((record.monthly_metric_id, request.get("monthly_metric_id")))
            if uses_target:
                target_ids.add(request.get("target_id"))
    return tuple(ids - {None} for ids in (attribution_ids, metric_ids, target_ids, rollup_metric_ids, adopted_rollup_ids, settlement_ids))


def _stale_sources(selected):
    attributions, metrics, targets, rollup_metrics, adopted_rollups, settlements = selected
    invalidated = MonthlyMetric.objects.filter(pk__in=rollup_metrics).filter(
        Q(no_live_invalidated_at__isnull=False) | Q(live_fact_invalidated_at__isnull=False),
    ).values_list("pk", "no_live_invalidated_at", "live_fact_invalidated_at")
    no_live, live_fact = set(), set()
    for metric_id, no_live_at, live_fact_at in invalidated:
        if no_live_at is not None:
            no_live.add(metric_id)
        if live_fact_at is not None and metric_id in adopted_rollups:
            live_fact.add(metric_id)
    return (_stale_selected_attributions(attributions), stale_month_source_ids(MonthlyMetric, metrics),
            stale_month_source_ids(MonthlyTarget, targets), no_live, live_fact, stale_settlement_feedback_ids(settlements))


def _payload(record, *, selected=None, stale=None):
    request = record.request_snapshot
    selected = _selected_sources(record) if selected is None else selected
    if stale is None:
        stale = _stale_sources(selected)
    stale_attributions, stale_metrics, stale_targets, no_live, live_fact, stale_settlements = (
        known & past for known, past in zip(selected, stale, strict=True)
    )
    sources = [_source_payload(line) for line in record.sources.all()]
    settlement = next((line for line in sources if line["kind"] == PerformanceInputSource.Kind.PROJECT_SETTLEMENT), None)
    return {
        "id": record.pk, "input_key": record.input_key, "source_record_key": record.source_record_key,
        "source_version_key": record.source_version_key, "source_reference": record.source_reference,
        "employee_id": record.employee_id, "employee_name": record.employee.full_name, "employment_id": record.employment_id,
        "employee_no": record.employment.employee_no if record.employment_id else None,
        "member_plan_id": record.member_plan_id, "plan_version_id": record.plan_version_id, "member_id": record.member_id,
        "binding_label": _binding_label(record.member_plan) if record.member_plan_id else None,
        "stale_member_plan": getattr(record, "stale_member_plan", False),
        "business_period_start": record.business_period_start, "business_period_end": record.business_period_end,
        "monthly_metric_id": record.monthly_metric_id, "monthly_metric_revision": record.monthly_metric.revision_no if record.monthly_metric_id else None,
        "target_id": record.target_id, "target_revision": record.target.revision_no if record.target_id else None,
        "requested_monthly_metric_id": request.get("monthly_metric_id"), "requested_target_id": request.get("target_id"),
        "settlement_feedback_id": settlement["source_id"] if settlement else None,
        "settlement_feedback_revision": settlement["source_revision"] if settlement else None,
        "requested_settlement_feedback_id": request.get("settlement_feedback_id"),
        "settlement_coverage_note": request.get("settlement_coverage_note"),
        "settlement_amount": _decimal_text(record.settlement_amount), "stale_settlement_feedback_ids": sorted(stale_settlements),
        "attribution_ids": request.get("attribution_ids", []), "managed_projects": request.get("managed_projects", []),
        "stale_attribution_ids": sorted(stale_attributions),
        "stale_monthly_metric_ids": sorted(stale_metrics | no_live | live_fact), "stale_target_ids": sorted(stale_targets),
        "no_live_invalidated_monthly_metric_ids": sorted(no_live),
        "live_fact_invalidated_monthly_metric_ids": sorted(live_fact),
        "personal_gmv": _decimal_text(record.personal_gmv), "personal_gsv": _decimal_text(record.personal_gsv),
        "ad_spend_amount": _decimal_text(record.ad_spend_amount), "target_amount": _decimal_text(record.target_amount),
        "extra_values": record.extra_values, "sources": sources,
        "incomplete_reason": record.incomplete_reason, "status_code": record.status_code, "revision_no": record.revision_no,
        "is_latest": not getattr(record, "has_successor", False),
    }


def _managed_payload(items):
    if not isinstance(items, list) or len(items) > MAX_SOURCES:
        raise PreviewRequestError(400)
    required = {"member_id", "covered_from", "covered_to"}
    optional = {"monthly_metric_id", "target_id"}
    results = []
    for item in items:
        if not isinstance(item, dict) or not required <= item.keys() or item.keys() - required - optional:
            raise PreviewRequestError(400)
        results.append(ManagedProjectSource(
            _id(item["member_id"]), _date(item["covered_from"]), _date(item["covered_to"]),
            _optional_id(item, "monthly_metric_id"), _optional_id(item, "target_id"),
        ))
    return results


@preview_endpoint("GET", "POST")
def inputs(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        month = _date(query.get("period_month"))
        if month.day != 1:
            raise PreviewRequestError(400)
        rows = PerformanceInput.objects.filter(period_month=month).select_related(
            "employee", "employment", "member_plan__project_room__project", "member_plan__project_room__room",
            "member_plan__plan", "member_plan__plan_version", "member_plan__project", "monthly_metric", "target",
        ).annotate(
            has_successor=Exists(PerformanceInput.objects.filter(supersedes_id=OuterRef("pk"))),
            stale_member_plan=Exists(MemberPlan.objects.filter(supersedes_id=OuterRef("member_plan_id"), status_code=CONFIRMED)),
        )
        source_rows = PerformanceInputSource.objects.select_related(
            "managed_project_member__project", "attribution", "monthly_metric", "target", "settlement_feedback__project",
        )
        rows = list(rows.prefetch_related(Prefetch("sources", queryset=source_rows)).order_by("-id")[:MAX_ROWS])
        all_selected = [set(), set(), set(), set(), set(), set()]
        selected_by_id = {}
        for row in rows:
            selected = _selected_sources(row)
            selected_by_id[row.pk] = selected
            for collected, source_ids in zip(all_selected, selected, strict=True):
                collected.update(source_ids)
        stale = _stale_sources(all_selected)
        return JsonResponse({"items": [_payload(row, selected=selected_by_id[row.pk], stale=stale) for row in rows]})

    _query(request, set())
    id_fields = {"employment_id", "member_plan_id", "plan_version_id", "member_id", "monthly_metric_id", "target_id",
                 "settlement_feedback_id", "supersedes_id"}
    payload = _body(request, {"employee_id", "input_key", "period_month", "business_period_start", "business_period_end",
                              "source_record_key", "source_version_key"}, id_fields | {
        "attribution_ids", "managed_projects", "correction_reason", "source_reference", "settlement_coverage_note",
    })
    attribution_ids = payload.get("attribution_ids", [])
    if not isinstance(attribution_ids, list) or len(attribution_ids) > MAX_SOURCES:
        raise PreviewRequestError(400)
    record = record_performance_input(
        employee_id=_id(payload["employee_id"]), input_key=_text(payload["input_key"], 64),
        period_month=_date(payload["period_month"]), business_period_start=_date(payload["business_period_start"]),
        business_period_end=_date(payload["business_period_end"]), source_system_code="MANUAL",
        source_record_key=_text(payload["source_record_key"], 128), source_version_key=_text(payload["source_version_key"], 64),
        source_reference=_text(payload["source_reference"], 255) if "source_reference" in payload else None,
        correction_reason=_text(payload["correction_reason"], 2000) if "correction_reason" in payload else None,
        settlement_coverage_note=_text(payload["settlement_coverage_note"], 2000) if "settlement_coverage_note" in payload else None,
        attribution_ids=[_id(value) for value in attribution_ids], managed_projects=_managed_payload(payload.get("managed_projects", [])),
        **{field: _optional_id(payload, field) for field in id_fields},
    )
    return JsonResponse(_payload(record), status=201)


@preview_endpoint("POST")
def confirm(request, record_id):
    _query(request, set())
    _body(request, set())
    return JsonResponse(_payload(confirm_performance_input(_id(record_id))))


urlpatterns = [
    path("api/preview/performance-input-options/", options),
    path("api/preview/performance-inputs/", inputs),
    path("api/preview/performance-inputs/<int:record_id>/confirm/", confirm),
]
