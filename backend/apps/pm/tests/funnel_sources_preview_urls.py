"""隔离工作区的高阶指标定义和漏斗原始依据入口。"""

from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.pm.metrics_models import MetricDefinition
from apps.pm.models import ConfirmationStatus
from apps.pm.services.funnel_sources import funnel_definitions, funnel_sources, record_funnel_definition, record_funnel_source
from apps.pm.services.metrics import confirm_metric_capture
from apps.pm.tests.business_preview_urls import MAX_ROWS, PreviewRequestError, _body, _date, _id, _query, _text, preview_endpoint
from apps.pm.tests.schedule_preview_urls import _local_datetime


def _definition(row):
    return {"id": row.pk, "metric_code": row.metric_code, "name": row.name, "unit_code": row.unit_code,
            "value_kind_code": row.value_kind_code, "definition_version": row.definition_version,
            "definition_text": row.definition_text}


def _source(row):
    by_definition = {value.metric_definition_id: value for value in row.values.all()}
    fields = []
    for position, raw in enumerate(row.raw_payload["fields"], start=1):
        value = by_definition.get(raw["metric_definition_id"])
        adopted = None
        if value is not None:
            adopted = {
                MetricDefinition.Kind.DECIMAL: value.decimal_value,
                MetricDefinition.Kind.INTEGER: value.integer_value,
                MetricDefinition.Kind.TEXT: value.text_value,
            }[value.metric_definition.value_kind_code]
        fields.append({
            "position": position, "raw_label": raw["raw_label"], "raw_value": raw["raw_value"], "raw_unit": raw["raw_unit"],
            "mapping_status": "MAPPED" if value is not None else "UNMAPPED",
            "metric_definition": _definition(value.metric_definition) if value is not None else None,
            "value": str(adopted) if adopted is not None else None,
        })
    can_correct = not row.has_newer and row.is_fact_current and row.status_code != ConfirmationStatus.VOID
    return {
        "id": row.pk, "project_id": row.project_id, "scope_code": row.scope_code, "session_id": row.session_id,
        "project_room_id": row.project_room_id, "room_name": row.project_room.room.name, "business_date": row.business_date,
        "captured_at": timezone.localtime(row.captured_at).isoformat(), "source_record_key": row.source_record_key,
        "source_version_key": row.source_version_key, "source_reference": row.source_reference, "revision_no": row.revision_no,
        "supersedes_id": row.supersedes_id, "status_code": row.status_code, "fields": fields,
        "correction_reason": row.correction_reason, "is_current": row.is_current,
        "can_confirm": can_correct and row.status_code == ConfirmationStatus.DRAFT, "can_correct": can_correct,
    }


def _project_id(request):
    query = _query(request, {"project_id"})
    raw = query.get("project_id", "")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
        raise PreviewRequestError(400)
    return _id(int(raw))


def _lookup(project_id, record_id):
    row = funnel_sources(project_id).filter(pk=_id(record_id)).first()
    if row is None:
        raise PreviewRequestError(404)
    return row


@preview_endpoint("GET", "POST")
def definitions(request):
    _query(request, set())
    if request.method == "GET":
        return JsonResponse({"items": [_definition(row) for row in funnel_definitions()[:MAX_ROWS]]})
    payload = _body(request, {"metric_code", "name", "unit_code", "value_kind_code", "definition_version", "definition_text"})
    row = record_funnel_definition(**payload)
    return JsonResponse(_definition(row), status=201)


@preview_endpoint("GET", "POST")
def sources(request):
    if request.method == "GET":
        rows = funnel_sources(_project_id(request)).order_by("-id")[:MAX_ROWS]
        return JsonResponse({"items": [_source(row) for row in rows]})
    _query(request, set())
    payload = _body(request, {"project_id", "scope_code", "source_record_key", "source_version_key", "source_reference", "captured_at", "fields"},
                    {"session_id", "project_room_id", "business_date", "supersedes_id", "correction_reason", "confirm"})
    ids = {field: _id(payload[field]) for field in ("project_id", "session_id", "project_room_id", "supersedes_id") if field in payload}
    row = record_funnel_source(
        **ids, scope_code=_text(payload["scope_code"], 32), source_record_key=_text(payload["source_record_key"], 128),
        source_version_key=_text(payload["source_version_key"], 64), source_reference=_text(payload["source_reference"], 255),
        captured_at=_local_datetime(payload["captured_at"]), fields=payload["fields"], confirm=payload.get("confirm", False),
        business_date=_date(payload["business_date"]) if "business_date" in payload else None,
        correction_reason=_text(payload["correction_reason"], 4000) if "correction_reason" in payload else None,
    )
    return JsonResponse(_source(_lookup(row.project_id, row.pk)), status=201)


@preview_endpoint("GET")
def source_detail(request, record_id):
    return JsonResponse(_source(_lookup(_project_id(request), record_id)))


@preview_endpoint("POST")
def confirm_source(request, record_id):
    _query(request, set())
    project_id = _id(_body(request, {"project_id"})["project_id"])
    row = _lookup(project_id, record_id)
    confirm_metric_capture(row.pk)
    return JsonResponse(_source(_lookup(project_id, row.pk)))


urlpatterns = [
    path("api/preview/operating/funnel-definitions/", definitions),
    path("api/preview/operating/funnel-sources/", sources),
    path("api/preview/operating/funnel-sources/<int:record_id>/", source_detail),
    path("api/preview/operating/funnel-sources/<int:record_id>/confirm/", confirm_source),
]
