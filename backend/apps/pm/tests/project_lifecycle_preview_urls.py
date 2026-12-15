"""隔离预览的项目维护、合同依据与项目月度目标入口。"""

from calendar import monthrange

from django.db.models import Q
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.hr.models import Employee
from apps.infra.api.protocol import error_payload
from apps.org.models import Department
from apps.pm.models import ConfirmationStatus, LiveRoom, Project, ProjectTerms
from apps.pm.project_lifecycle_models import TargetBreakdown
from apps.pm.services.project_health import get_project_health_history
from apps.pm.services.project_lifecycle import (
    StaleBudgetSuggestion, confirm_monthly_target, end_project, get_scope_weight_candidates, record_monthly_target,
    replace_project_rooms, replace_project_roster, revise_project, revise_project_terms, suggest_day_weight_targets,
    suggest_scope_weight_targets,
)
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _ids, _query, _text, _today, preview_endpoint,
)
from apps.pm.tests.schedule_preview_urls import _local_datetime


BUDGET_AMOUNT_FIELDS = {"target_gsv", "target_settlement", "target_roi"}


def _month(value):
    month = _date(value)
    if month.day != 1:
        raise PreviewRequestError(400)
    return month


def _options(choices):
    return [{"value": value, "label": label} for value, label in choices]


def _target(row):
    adopted = row.original_budget_payload.get("day_weight_suggestion")
    scopes = row.original_budget_payload.get("scope_weight_suggestions", [])
    return {"id": row.pk, "revision_no": row.revision_no, "status_code": row.status_code, "supersedes_id": row.supersedes_id,
            "target_gsv": _decimal_text(row.target_gsv), "target_settlement": _decimal_text(row.target_settlement),
            "target_roi": _decimal_text(row.target_roi), "change_reason": row.change_reason,
            "decomposition_rule_version": row.decomposition_rule_version,
            "day_weight_basis": adopted["evidence"]["basis"] if adopted else None,
            "scope_weight_suggestions": [{"basis": item["evidence"]["basis"], "items": item["evidence"]["items"]} for item in scopes],
            "breakdowns": [{"target_scope_code": line.target_scope_code, "business_date": line.business_date,
                            "member_id": line.member_id, "member_name": line.member.employee.full_name if line.member_id else None,
                            "project_room_id": line.project_room_id,
                            "room_name": line.project_room.room.name if line.project_room_id else None,
                            "metric_code": line.metric_code,
                            "target_value": format(line.target_value, ".2f")
                            if line.metric_code == "SETTLEMENT" and line.target_value is not None else _decimal_text(line.target_value),
                            "weight": _decimal_text(line.weight), "basis_note": line.basis_note} for line in row.breakdowns.all()]}


def _day_weight_basis(payload):
    if not isinstance(payload, dict) or payload.keys() != {"day_weights", "tail_day"}:
        raise PreviewRequestError(400)
    rows = payload["day_weights"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 31:
        raise PreviewRequestError(400)
    parsed = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"business_date", "weight"}:
            raise PreviewRequestError(400)
        parsed.append({"business_date": _date(row["business_date"]).isoformat(), "weight": _text(row["weight"], 32)})
    return {"day_weights": parsed, "tail_day": _date(payload["tail_day"]).isoformat()}


def _day_weight_adoption(payload):
    if not isinstance(payload, dict) or payload.keys() != {"basis", "digest"}:
        raise PreviewRequestError(400)
    return {"basis": _day_weight_basis(payload["basis"]), "digest": _text(payload["digest"], 64)}


def _scope_weight_basis(payload):
    if not isinstance(payload, dict) or payload.keys() != {"scope_code", "weights", "tail_id"}:
        raise PreviewRequestError(400)
    if payload["scope_code"] not in ("ROOM", "EMPLOYEE"):
        raise PreviewRequestError(400)
    rows = payload["weights"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise PreviewRequestError(400)
    weights = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"object_id", "weight"}:
            raise PreviewRequestError(400)
        weights.append({"object_id": _id(row["object_id"]), "weight": _text(row["weight"], 32)})
    return {"scope_code": payload["scope_code"], "weights": weights, "tail_id": _id(payload["tail_id"])}


def _scope_weight_adoptions(payload):
    if not isinstance(payload, list) or len(payload) > 2:
        raise PreviewRequestError(400)
    if any(not isinstance(item, dict) or item.keys() != {"basis", "digest"} for item in payload):
        raise PreviewRequestError(400)
    return [{"basis": _scope_weight_basis(item["basis"]), "digest": _text(item["digest"], 64)} for item in payload]


@preview_endpoint("GET")
def health_history(request):
    query = _query(request, {"project_id", "as_of", "page"})
    ids = (query.get("project_id", ""), query.get("page", "1"))
    if any(not raw.isascii() or not raw.isdecimal() or len(raw) > 19 for raw in ids):
        raise PreviewRequestError(400)
    project_id, page = (_id(int(raw)) for raw in ids)
    report = get_project_health_history(
        project_id=project_id, as_of=_local_datetime(query["as_of"]) if "as_of" in query else None, page=page,
    )
    if report is None:
        raise PreviewRequestError(404)
    return JsonResponse(report)


@preview_endpoint("GET")
def context(request):
    query = _query(request, {"project_id", "period_month"})
    try:
        project_id = _id(int(query["project_id"]))
        month = _month(query["period_month"])
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None
    project = Project.objects.filter(pk=project_id).first()
    if project is None:
        raise PreviewRequestError(404)
    today = _today()
    latest_day = month.replace(day=monthrange(month.year, month.month)[1])
    first_valid_day = max(month, project.starts_on)
    last_valid_day = min(latest_day, project.ends_on or latest_day)
    active = Q(valid_from__lte=today) & (Q(valid_to__isnull=True) | Q(valid_to__gt=today))
    rooms = project.room_links.exclude(status_code=ConfirmationStatus.VOID).select_related("room").order_by("-valid_from", "id")[:MAX_ROWS]
    roster = project.members.filter(status_code=ConfirmationStatus.CONFIRMED, project_room__isnull=True,
                                    role_code__in=("PROJECT_LEAD", "HOST")).filter(active).select_related("employee")
    members = project.members.filter(status_code=ConfirmationStatus.CONFIRMED, valid_from__lte=latest_day).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=month),
    ).select_related("employee").order_by("employee__full_name", "role_code", "id")[:MAX_ROWS]
    versions = project.versions.order_by("-revision_no")[:MAX_ROWS]
    terms = project.terms_versions.order_by("-revision_no")[:MAX_ROWS]
    targets = project.monthly_targets.filter(period_month=month).prefetch_related(
        "breakdowns__member__employee", "breakdowns__project_room__room",
    ).order_by("-revision_no")[:MAX_ROWS]
    scope_weight_options = get_scope_weight_candidates(project_id=project_id, period_month=month) if first_valid_day <= last_valid_day else {
        "room_options": [], "member_options": [],
    }
    return JsonResponse({
        "today": today,
        "project": {"id": project.pk, "name": project.name, "department_id": project.department_id,
                    "health_code": project.health_code, "grade_code": project.grade_code, "assessment_note": project.assessment_note,
                    "current_revision_no": project.current_revision_no, "status_code": project.status_code,
                    "starts_on": project.starts_on, "ends_on": project.ends_on},
        "versions": [{"id": row.pk, "revision_no": row.revision_no, "name": row.project_name_snapshot,
                      "department_name": row.department_name_snapshot, "status_code": row.project_status_code,
                      "health_code": row.health_code, "effective_from_at": timezone.localtime(row.effective_from_at).isoformat(),
                      "effective_to_at": timezone.localtime(row.effective_to_at).isoformat() if row.effective_to_at else None,
                      "change_reason": row.change_reason} for row in versions],
        "rooms": [{"id": row.pk, "room_id": row.room_id, "name": row.room.name,
                   "valid_from": row.valid_from, "valid_to": row.valid_to} for row in rooms],
        "roster": [{"id": row.pk, "employee_id": row.employee_id, "name": row.employee.full_name,
                    "role_code": row.role_code, "role_name": row.role_name_snapshot} for row in roster[:MAX_ROWS]],
        "terms": [{"id": row.pk, "revision_no": row.revision_no, "valid_from": row.valid_from,
                   "valid_to": row.valid_to, "status_code": row.status_code, "terms_reference": row.terms_reference,
                   "commission_kind_code": row.commission_kind_code, "commission_kind_label": row.get_commission_kind_code_display(),
                   "commission_rate": _decimal_text(row.commission_rate), "commission_amount": _decimal_text(row.commission_amount),
                   "commission_note": row.commission_note, "base_service_fee": _decimal_text(row.base_service_fee),
                   "settlement_rate": _decimal_text(row.settlement_rate), "invoice_tax_rate": _decimal_text(row.invoice_tax_rate),
                   "cooperation_mode_code": row.cooperation_mode_code} for row in terms],
        "targets": [_target(row) for row in targets],
        "valid_budget_days": {"date_from": first_valid_day, "date_to": last_valid_day} if first_valid_day <= last_valid_day else None,
        "room_options": list(LiveRoom.objects.filter(is_active=True).order_by("room_code", "id").values("id", "name")[:MAX_ROWS]),
        "department_options": list(Department.objects.filter(is_active=True).order_by("name", "id").values("id", "name")[:MAX_ROWS]),
        "employee_options": [{"id": row.pk, "name": row.full_name} for row in Employee.objects.filter(
            record_state_code=Employee.State.ACTIVE).order_by("full_name", "id")[:MAX_ROWS]],
        "member_options": [{"id": row.pk, "name": f"{row.employee.full_name} · {row.role_name_snapshot}"} for row in members],
        "scope_weight_options": scope_weight_options,
        "cooperation_modes": _options(ProjectTerms.CooperationMode.choices),
        "commission_kinds": _options(ProjectTerms.CommissionKind.choices),
        "breakdown_scopes": _options(TargetBreakdown.Scope.choices),
        "breakdown_metrics": _options(TargetBreakdown.Metric.choices),
    })


@preview_endpoint("POST")
def profile(request):
    _query(request, set())
    data = _body(request, {"project_id", "expected_revision_no", "effective_at", "change_reason"},
                 {"name", "department_id", "health_code", "grade_code", "assessment_note"})
    values = {}
    for key, maximum in (("name", 128), ("health_code", 32), ("grade_code", 32), ("assessment_note", 4000)):
        if key in data:
            values[key] = None if data[key] is None else _text(data[key], maximum)
    if "department_id" in data:
        values["department_id"] = _id(data["department_id"])
    row = revise_project(project_id=_id(data["project_id"]), expected_revision_no=_id(data["expected_revision_no"]),
                         effective_at=_local_datetime(data["effective_at"]), change_reason=_text(data["change_reason"], 4000), **values)
    return JsonResponse({"id": row.pk, "revision_no": row.revision_no}, status=201)


@preview_endpoint("POST")
def rooms(request):
    _query(request, set())
    data = _body(request, {"project_id", "effective_on", "room_ids", "change_reason"})
    rows = replace_project_rooms(project_id=_id(data["project_id"]), effective_on=_date(data["effective_on"]),
                                 room_ids=_ids(data["room_ids"], 20), change_reason=_text(data["change_reason"], 4000))
    return JsonResponse({"ids": [row.pk for row in rows]})


@preview_endpoint("POST")
def roster(request):
    _query(request, set())
    data = _body(request, {"project_id", "effective_on", "leader_id", "host_ids", "change_reason"})
    rows = replace_project_roster(project_id=_id(data["project_id"]), effective_on=_date(data["effective_on"]),
                                   leader_id=_id(data["leader_id"]), host_ids=_ids(data["host_ids"], 5),
                                   change_reason=_text(data["change_reason"], 4000))
    return JsonResponse({"ids": [row.pk for row in rows]})


@preview_endpoint("POST")
def terms(request):
    _query(request, set())
    amounts = {"base_service_fee", "settlement_rate", "commission_rate", "commission_amount", "invoice_tax_rate"}
    data = _body(request, {"project_id", "effective_on", "terms_reference", "cooperation_mode_code", "commission_kind_code"},
                 {*amounts, "commission_note"})
    values = {name: _text(data[name], 48) for name in amounts if name in data}
    row = revise_project_terms(project_id=_id(data["project_id"]), effective_on=_date(data["effective_on"]),
                               terms_reference=_text(data["terms_reference"], 4000),
                               cooperation_mode_code=_text(data["cooperation_mode_code"], 32),
                               commission_kind_code=_text(data["commission_kind_code"], 32),
                               commission_note=_text(data["commission_note"], 4000) if "commission_note" in data else None, **values)
    return JsonResponse({"id": row.pk, "revision_no": row.revision_no}, status=201)


@preview_endpoint("POST")
def end(request):
    _query(request, set())
    data = _body(request, {"project_id", "expected_revision_no", "ends_on", "change_reason"})
    row = end_project(project_id=_id(data["project_id"]), expected_revision_no=_id(data["expected_revision_no"]),
                      ends_on=_date(data["ends_on"]), change_reason=_text(data["change_reason"], 4000))
    return JsonResponse({"id": row.pk, "revision_no": row.revision_no}, status=201)


@preview_endpoint("POST")
def targets(request):
    _query(request, set())
    data = _body(request, {"project_id", "period_month", "request_key", "breakdowns"},
                 BUDGET_AMOUNT_FIELDS | {"supersedes_id", "change_reason", "day_weight_suggestion", "scope_weight_suggestions"})
    rows = data["breakdowns"]
    if not isinstance(rows, list) or len(rows) > 366:
        raise PreviewRequestError(400)
    parsed = []
    for row in rows:
        allowed = {"target_scope_code", "metric_code", "business_date", "member_id", "project_room_id", "target_value", "weight", "basis_note"}
        if not isinstance(row, dict) or row.keys() - allowed or not {"target_scope_code", "metric_code"} <= row.keys():
            raise PreviewRequestError(400)
        parsed.append({key: _date(value) if key == "business_date" else _id(value) if key in ("member_id", "project_room_id")
                       else _text(value, 4000 if key == "basis_note" else 48) for key, value in row.items()})
    try:
        row = record_monthly_target(
            project_id=_id(data["project_id"]), period_month=_month(data["period_month"]),
            request_key=_text(data["request_key"], 64), breakdowns=parsed,
            supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
            change_reason=_text(data["change_reason"], 4000) if "change_reason" in data else None,
            day_weight_suggestion=_day_weight_adoption(data["day_weight_suggestion"]) if "day_weight_suggestion" in data else None,
            scope_weight_suggestions=_scope_weight_adoptions(data["scope_weight_suggestions"]) if "scope_weight_suggestions" in data else None,
            **{key: _text(data[key], 48) for key in BUDGET_AMOUNT_FIELDS if key in data},
        )
    except StaleBudgetSuggestion:
        return JsonResponse(error_payload(400), status=409)
    return JsonResponse(_target(row), status=201)


@preview_endpoint("POST")
def day_weight_suggestion(request):
    _query(request, set())
    data = _body(request, {"project_id", "period_month", "day_weights", "tail_day"}, BUDGET_AMOUNT_FIELDS)
    basis = _day_weight_basis({"day_weights": data["day_weights"], "tail_day": data["tail_day"]})
    return JsonResponse(suggest_day_weight_targets(
        project_id=_id(data["project_id"]), period_month=_month(data["period_month"]), **basis,
        **{key: _text(data[key], 48) for key in BUDGET_AMOUNT_FIELDS if key in data},
    ))


@preview_endpoint("POST")
def scope_weight_suggestion(request):
    _query(request, set())
    basis_fields = {"scope_code", "weights", "tail_id"}
    data = _body(request, {"project_id", "period_month", *basis_fields}, BUDGET_AMOUNT_FIELDS)
    basis = _scope_weight_basis({key: data[key] for key in basis_fields})
    return JsonResponse(suggest_scope_weight_targets(
        project_id=_id(data["project_id"]), period_month=_month(data["period_month"]), **basis,
        **{key: _text(data[key], 48) for key in BUDGET_AMOUNT_FIELDS if key in data},
    ))


@preview_endpoint("POST")
def confirm_target(request, target_id):
    _query(request, set())
    _body(request, set())
    try:
        return JsonResponse(_target(confirm_monthly_target(_id(target_id))))
    except StaleBudgetSuggestion:
        return JsonResponse(error_payload(400), status=409)


urlpatterns = [
    path("api/preview/project-lifecycle/health-history/", health_history),
    path("api/preview/project-lifecycle/", context),
    path("api/preview/project-lifecycle/profile/", profile),
    path("api/preview/project-lifecycle/rooms/", rooms),
    path("api/preview/project-lifecycle/roster/", roster),
    path("api/preview/project-lifecycle/terms/", terms),
    path("api/preview/project-lifecycle/end/", end),
    path("api/preview/project-lifecycle/targets/", targets),
    path("api/preview/project-lifecycle/targets/day-weight-suggestion/", day_weight_suggestion),
    path("api/preview/project-lifecycle/targets/scope-weight-suggestion/", scope_weight_suggestion),
    path("api/preview/project-lifecycle/targets/<int:target_id>/confirm/", confirm_target),
]
