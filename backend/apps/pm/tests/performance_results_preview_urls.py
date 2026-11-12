"""隔离预览中维护方案草稿并计算、复核绩效结果。"""

from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.http import JsonResponse
from django.urls import path

from apps.hr.models import PerformancePlan, PerformancePlanVersion, RecordStatus
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.hr_exports import export_performance_results_csv, get_performance_results_export_status
from apps.hr.services.performance import (
    COMPLETION_METRICS, CONFIGURED_ENGINE_VERSION, MAX_BANDS, SUPPORTED_ENGINE_VERSIONS, TIER_ENGINE_VERSION,
    create_configured_plan_version, create_plan, create_plan_version, plan_completion_codes, trial_plan_breakdown,
)
from apps.hr.services.performance_inputs import (
    PROJECT_SETTLEMENT, SETTLEMENT_COMPLETION, performance_input_sources_need_review, performance_sources_need_review,
)
from apps.hr.services.performance_results import (
    calculate_performance_result, confirm_performance_result, get_performance_component_snapshot,
    get_performance_item_amounts, get_performance_item_snapshot,
)
from apps.hr.special_event_models import SpecialEvent
from apps.pm.models import ConfirmationStatus, ProjectRoom
from apps.pm.services.operations import ROOM_ROLE_NAMES
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _monthly_export_query,
    _private_csv, _private_export_status, _query, _text, preview_endpoint,
)


CONFIRMED = RecordStatus.CONFIRMED
MONEY_INPUTS = {
    "personal_gsv": "个人 GSV", "personal_gmv": "个人 GMV", "personal_ad_spend": "个人投放消耗",
    "project_gsv": "品牌 GSV", "project_gmv": "品牌 GMV", "project_ad_spend": "品牌投放消耗",
    PROJECT_SETTLEMENT: "品牌结款实际",
    "target_gsv": "GSV 目标", "target_settlement": "结款目标",
}
TIER_BASES = {code: MONEY_INPUTS[code] for code in ("personal_gsv", "project_gsv", PROJECT_SETTLEMENT)}
TIER_SELECTORS = {**TIER_BASES, "session_interval_roi": "已确认实播区间 ROI"}
COMPLETION_LABELS = {
    "project_gsv_completion": "品牌 GSV 完成率",
    SETTLEMENT_COMPLETION: "品牌结款完成率",
}
CONFIGURED_INPUTS = {
    **{code: (label, "CNY") for code, label in MONEY_INPUTS.items()},
    "session_interval_roi": ("已确认实播区间 ROI", "RATIO"),
    "target_roi": ("ROI 目标", "RATIO"),
}


def _configured_plan(body):
    codes = body.get("input_codes")
    if not isinstance(codes, list) or any(not isinstance(code, str) or code not in CONFIGURED_INPUTS for code in codes):
        raise PreviewRequestError(400)
    inputs = [{"code": code, "value_type": "DECIMAL", "unit_code": CONFIGURED_INPUTS[code][1]} for code in codes]
    parameters = body.get("parameters", [])
    if not isinstance(parameters, list) or any(
        not isinstance(parameter, dict) or parameter.keys() != {"code", "unit_code", "value"}
        or not isinstance(parameter["value"], str) for parameter in parameters
    ):
        raise PreviewRequestError(400)
    return {
        "input_schema": inputs,
        "parameter_values": [{**parameter, "value_type": "DECIMAL"} for parameter in parameters],
        "components": body.get("components"),
    }


def _tier_plan(body):
    """由明确选择的计提指标、选档依据及可选完成率生成结构化方案。"""
    if not {"base_code", "selector_code", "tier_mode", "bands"} <= body.keys() or {"amount", "metric_code", "rate"} & body.keys():
        raise PreviewRequestError(400)
    base = _text(body["base_code"], 48)
    selector = _text(body["selector_code"], 48)
    if base not in TIER_BASES or selector not in TIER_SELECTORS or (selector == "session_interval_roi" and base != "personal_gsv"):
        raise PreviewRequestError(400)
    mode = body["tier_mode"]
    items = body["bands"]
    if mode not in ("WHOLE", "PROGRESSIVE") or not isinstance(items, list) or not 1 <= len(items) <= MAX_BANDS:
        raise PreviewRequestError(400)
    bands, parameters = [], []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict) or item.keys() != {"lower", "upper", "lower_inclusive", "upper_inclusive", "rate"}:
            raise PreviewRequestError(400)
        rate_code = f"tier_rate_{index}"
        parameters.append({"code": rate_code, "value_type": "DECIMAL", "unit_code": "RATIO", "value": _text(item["rate"], 48)})
        bands.append({
            "lower": _text(item["lower"], 48) if item["lower"] is not None else None,
            "upper": _text(item["upper"], 48) if item["upper"] is not None else None,
            "lower_inclusive": item["lower_inclusive"], "upper_inclusive": item["upper_inclusive"], "rate": rate_code,
        })
    expression = {"kind": "tier", "mode": mode, "selector": {"kind": "input", "code": selector},
                  "base": {"kind": "input", "code": base}, "bands": bands}
    completion = body.get("completion_codes", [])
    if not isinstance(completion, list) or len(completion) > 1 or any(
        not isinstance(code, str) or code not in COMPLETION_LABELS for code in completion
    ):
        raise PreviewRequestError(400)
    input_codes = [base, selector]
    for code in completion:
        input_codes.extend(COMPLETION_METRICS[code])
        expression = {"kind": "call", "operator": "MUL", "arguments": [expression, {"kind": "completion", "code": code}]}
    if PROJECT_SETTLEMENT in input_codes and {"personal_gsv", "session_interval_roi"} & set(input_codes):
        raise PreviewRequestError(400)
    inputs = [{"code": code, "value_type": "DECIMAL", "unit_code": "RATIO" if code == "session_interval_roi" else "CNY"}
              for code in dict.fromkeys(input_codes)]
    return expression, inputs, parameters


def _result(row):
    amounts = get_performance_item_amounts(row)
    source_needs_review = getattr(row, "source_needs_review", None)
    if source_needs_review is None:
        source_needs_review = row.performance_input_id is not None and performance_input_sources_need_review(row.performance_input_id)
    return {
        "id": row.pk, "employee_name": row.employee.full_name, "employee_no": row.employment.employee_no,
        "category": row.get_category_code_display(), "status_code": row.status_code, "revision_no": row.revision_no,
        "performance_input_id": row.performance_input_id, "special_event_id": row.special_event_id,
        "member_plan_id": row.member_plan_id, "plan_version_id": row.plan_version_id,
        "plan_name": row.plan_version.plan.name if row.plan_version_id else None,
        "plan_revision": row.plan_version.version_no if row.plan_version_id else None,
        "gross_amount": _decimal_text(amounts.gross_amount), "deduction_amount": _decimal_text(amounts.deduction_amount),
        "net_amount": _decimal_text(amounts.net_amount), "incomplete_reason": row.incomplete_reason,
        "is_latest": not hasattr(row, "successor"), "source_needs_review": source_needs_review,
    }


def _component_result(row):
    snapshot = get_performance_component_snapshot(row)
    component = row.component
    return {
        "id": row.pk, "name": snapshot.get("component_name", component.name), "status_code": row.status_code,
        "code": snapshot.get("component_code", component.component_code), "unit_code": snapshot.get("unit_code", component.unit_code),
        "contribution_code": snapshot.get("contribution_code", component.contribution_code), "failure_detail": row.failure_detail,
        "snapshot": snapshot,
    }


def _source_choices(month):
    inputs = PerformanceInput.objects.filter(status_code=CONFIRMED)
    newer_input = inputs.filter(input_key=OuterRef("input_key"), revision_no__gt=OuterRef("revision_no"))
    prior_input = PerformanceItem.objects.filter(performance_input__input_key=OuterRef("input_key")).order_by("-revision_no")
    eligible_inputs = inputs.filter(period_month=month, performance_item__isnull=True).exclude(Exists(newer_input))
    eligible_inputs = eligible_inputs.filter(~performance_sources_need_review("pk"))
    eligible_inputs = eligible_inputs.annotate(prior=Subquery(prior_input.values("pk")[:1])).select_related("employee", "employment", "plan_version__plan")
    events = SpecialEvent.objects.filter(status_code=CONFIRMED)
    newer_event = events.filter(event_key=OuterRef("event_key"), revision_no__gt=OuterRef("revision_no"))
    prior_event = PerformanceItem.objects.filter(special_event__event_key=OuterRef("event_key")).order_by("-revision_no")
    eligible_events = events.filter(period_month=month, performance_item__isnull=True, beneficiary_employment__isnull=False)
    eligible_events = eligible_events.exclude(Exists(newer_event)).annotate(prior=Subquery(prior_event.values("pk")[:1]))
    eligible_events = eligible_events.select_related("beneficiary_employment__employee")
    return [
        {"id": row.pk, "kind": "INPUT", "supersedes_id": row.prior,
         "label": f"{row.employee.full_name} · {row.employment.employee_no} · {row.plan_version.plan.name} · 输入 V{row.revision_no}"}
        for row in eligible_inputs.order_by("-id")[:MAX_ROWS]
    ] + [
        {"id": row.pk, "kind": "EVENT", "supersedes_id": row.prior,
         "label": f"{row.beneficiary_employment.employee.full_name} · {row.beneficiary_employment.employee_no} · "
                  f"{row.get_event_type_code_display()} · 事实 V{row.revision_no}"}
        for row in eligible_events.order_by("-id")[:MAX_ROWS]
    ]


@preview_endpoint("GET", "POST")
def results(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        month = _date(query.get("period_month"))
        if month.day != 1:
            raise PreviewRequestError(400)
        rows = PerformanceItem.objects.filter(period_month=month).select_related(
            "employee", "employment", "plan_version__plan", "successor",
        ).annotate(source_needs_review=performance_sources_need_review("performance_input_id")).order_by("-id")[:MAX_ROWS]
        return JsonResponse({"items": [_result(row) for row in rows], "sources": _source_choices(month)})
    _query(request, set())
    body = _body(request, set(), {"performance_input_id", "special_event_id", "supersedes_id", "correction_reason"})
    options = {field: _id(body[field]) for field in ("performance_input_id", "special_event_id", "supersedes_id") if field in body}
    if "correction_reason" in body:
        options["correction_reason"] = _text(body["correction_reason"], 2000)
    return JsonResponse(_result(calculate_performance_result(**options)), status=201)


@preview_endpoint("GET")
def details(request, result_id):
    _query(request, set())
    row = PerformanceItem.objects.filter(pk=_id(result_id)).select_related(
        "employee", "employment", "plan_version__plan", "successor",
    ).annotate(source_needs_review=performance_sources_need_review("performance_input_id")).first()
    if row is None:
        raise PreviewRequestError(404)
    return JsonResponse({
        **_result(row), "calculation": get_performance_item_snapshot(row),
        "components": [_component_result(component) for component in row.components.select_related("component")],
    })


@preview_endpoint("POST")
def confirm_result(request, result_id):
    _query(request, set())
    _body(request, set())
    return JsonResponse(_result(confirm_performance_result(_id(result_id))))


def _version(version):
    return {"id": version.pk, "plan_id": version.plan_id, "name": version.plan.name, "version_no": version.version_no,
            "status_code": version.status_code, "valid_from": version.valid_from, "valid_to": version.valid_to,
            "inputs": [definition["code"] for definition in version.input_schema], "role_merge_policy": version.role_merge_policy,
            "completion_codes": plan_completion_codes(version),
            **({"method": "CONFIGURED"} if version.engine_version == CONFIGURED_ENGINE_VERSION else {})}


@preview_endpoint("GET", "POST")
@transaction.atomic
def plans(request):
    _query(request, set())
    if request.method == "GET":
        definitions = PerformancePlan.objects.filter(is_active=True).order_by("name", "id")[:MAX_ROWS]
        versions = PerformancePlanVersion.objects.filter(plan__is_active=True, engine_version__in=SUPPORTED_ENGINE_VERSIONS)
        rooms = ProjectRoom.objects.filter(status_code=ConfirmationStatus.CONFIRMED).select_related("project", "room").order_by(
            "project__name", "room__room_code", "-valid_from", "pk",
        )[:MAX_ROWS]
        return JsonResponse({
            "plans": list(definitions.values("id", "name", "plan_code")),
            "versions": [_version(row) for row in versions.select_related("plan").prefetch_related("rules")
                         .order_by("plan__name", "-version_no")[:MAX_ROWS]],
            "metric_choices": [{"code": code, "label": label} for code, label in MONEY_INPUTS.items()],
            "tier_base_choices": [{"code": code, "label": label} for code, label in TIER_BASES.items()],
            "tier_selector_choices": [{"code": code, "label": label} for code, label in TIER_SELECTORS.items()],
            "completion_choices": [{"code": code, "label": label} for code, label in COMPLETION_LABELS.items()],
            "configured_input_choices": [{"code": code, "label": label, "unit_code": unit}
                                         for code, (label, unit) in CONFIGURED_INPUTS.items()],
            "role_merge_rooms": [{"id": row.pk, "label": f"{row.project.name} · {row.room.name} · {row.valid_from} 起"} for row in rooms],
            "role_merge_roles": [{"code": code, "label": label} for code, label in ROOM_ROLE_NAMES.items()],
        })
    tier_fields = {"base_code", "selector_code", "tier_mode", "bands", "completion_codes"}
    simple_fields = {"amount", "metric_code", "rate"}
    configured_fields = {"input_codes", "parameters", "components"}
    body = _body(request, {"valid_from", "method"},
                 {"valid_to", "plan_id", "plan_code", "plan_name", "role_merge_policy"} | simple_fields | tier_fields | configured_fields)
    if "plan_id" in body:
        if "plan_code" in body or "plan_name" in body:
            raise PreviewRequestError(400)
        plan_id = _id(body["plan_id"])
    else:
        if "plan_code" not in body or "plan_name" not in body:
            raise PreviewRequestError(400)
        plan_id = create_plan(plan_code=_text(body["plan_code"], 32), name=_text(body["plan_name"], 128)).pk
    inputs, parameters, execution = [], [], {}
    valid_from = _date(body["valid_from"])
    valid_to = _date(body["valid_to"]) if "valid_to" in body else None
    policy = body.get("role_merge_policy")
    if body["method"] == "CONFIGURED":
        if (tier_fields | simple_fields) & body.keys():
            raise PreviewRequestError(400)
        return JsonResponse(_version(create_configured_plan_version(
            plan_id=plan_id, valid_from=valid_from, valid_to=valid_to, role_merge_policy=policy, **_configured_plan(body),
        )), status=201)
    if configured_fields & body.keys():
        raise PreviewRequestError(400)
    if body["method"] == "TIER":
        expression, inputs, parameters = _tier_plan(body)
        execution = {"engine_version": TIER_ENGINE_VERSION}
    elif tier_fields & body.keys():
        raise PreviewRequestError(400)
    elif body["method"] == "FIXED" and "amount" in body and not {"metric_code", "rate"} & body.keys():
        expression = {"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": _text(body["amount"], 48)}
    elif body["method"] == "RATE" and {"metric_code", "rate"} <= body.keys() and "amount" not in body:
        code = _text(body["metric_code"], 48)
        if code not in MONEY_INPUTS:
            raise PreviewRequestError(400)
        inputs = [{"code": code, "value_type": "DECIMAL", "unit_code": "CNY"}]
        parameters = [{"code": "rate", "value_type": "DECIMAL", "unit_code": "RATIO", "value": _text(body["rate"], 48)}]
        expression = {"kind": "call", "operator": "MUL",
                      "arguments": [{"kind": "input", "code": code}, {"kind": "parameter", "code": "rate"}]}
    else:
        raise PreviewRequestError(400)
    return JsonResponse(_version(create_plan_version(
        plan_id=plan_id, valid_from=valid_from, valid_to=valid_to,
        expression=expression, input_schema=inputs, parameter_values=parameters, role_merge_policy=policy, **execution,
    )), status=201)


@preview_endpoint("POST")
def trial(request, version_id):
    _query(request, set())
    body = _body(request, {"inputs"})
    if not isinstance(body["inputs"], dict):
        raise PreviewRequestError(400)
    result, run = trial_plan_breakdown(version_id=_id(version_id), inputs=body["inputs"])
    response = {"amount": _decimal_text(result)}
    if run is not None:
        response.update(
            status_code="INCOMPLETE" if run.failure else "CALCULATED", incomplete_reason=run.failure,
            components=[{
                "code": row.component.component_code, "name": row.component.name, "status_code": row.status,
                "contribution_code": row.component.contribution_code, "unit_code": row.component.unit_code,
                "amount": row.snapshot["amount"], "result_value": row.snapshot["result_value"],
                "incomplete_reason": row.failure,
                "rules": [{"code": rule["rule_code"], "matched": rule["matched"], "selected": rule["selected"], "value": rule["raw_value"]}
                          for rule in row.snapshot["rule_evaluation_snapshot"]],
            } for row in run.components],
        )
    return JsonResponse(response)


@preview_endpoint("GET")
def export_status(request):
    selection = _monthly_export_query(request, "result_id")
    return _private_export_status(get_performance_results_export_status(**selection))


@preview_endpoint("GET")
def export_csv(request):
    selection = _monthly_export_query(request, "result_id")
    month = selection["period_month"].strftime("%Y-%m")
    suffix = f"-result-{selection['result_id']}" if "result_id" in selection else ""
    return _private_csv(export_performance_results_csv(**selection), f"performance-results-{month}{suffix}.csv")


urlpatterns = [
    path("api/preview/performance-results/", results),
    path("api/preview/performance-results/export/", export_status),
    path("api/preview/performance-results/export.csv", export_csv),
    path("api/preview/performance-results/<int:result_id>/", details),
    path("api/preview/performance-results/<int:result_id>/confirm/", confirm_result),
    path("api/preview/performance-plans/", plans),
    path("api/preview/performance-plans/<int:version_id>/trial/", trial),
]
