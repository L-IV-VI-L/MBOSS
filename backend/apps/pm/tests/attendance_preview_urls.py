"""在隔离预览登记有明确来源的出勤和实际参与证据。"""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse, JsonResponse
from django.urls import path
from django.utils import timezone

from apps.hr.models import AttendanceMonth, Employment, RecordStatus
from apps.hr.services.attendance import (
    AttendanceEvidenceInput, AttendanceLiveEvidenceError, AttendanceSource, stale_attendance_ids,
    confirm_attendance_month, get_attendance_evidence_version, list_attendance_live_evidence, record_attendance_month,
    stale_attendance_live_participant_ids,
)
from apps.hr.services.attendance_import import (
    ATTENDANCE_IMPORT_COLUMNS, commit_attendance_import, inspect_attendance_import_columns, preflight_attendance_import,
)
from kit.workbook_import import WORKBOOK_JSON_BYTES
from apps.pm.models import LiveParticipant
from apps.pm.services.operations import ROOM_ROLE_NAMES
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint,
)


def _period(value):
    month = _date(value)
    if month.day != 1 or month.year >= 9999:
        raise PreviewRequestError(400)
    end = (month + timedelta(days=32)).replace(day=1)
    return month, end


def _query_identifier(value):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal():
        raise PreviewRequestError(400)
    return _id(int(value))


def _payload(record):
    return {
        "id": record.pk,
        "employee_id": record.employee_id,
        "name": record.employee.full_name,
        "employment_id": record.employment_id,
        "employee_no": record.employment.employee_no if record.employment_id else None,
        "period_month": record.period_month,
        "required_units": _decimal_text(record.required_units),
        "credited_units": _decimal_text(record.credited_units),
        "rest_units": _decimal_text(record.rest_units),
        "unit_code": record.unit_code,
        "revision_no": record.revision_no,
        "status_code": record.status_code,
        "is_latest": not getattr(record, "has_successor", False),
        "source_record_key": record.source_record_key,
        "source_system_code": record.source_system_code,
        "source_version_key": record.source_version_key,
        "source_line_key": record.source_line_key,
        "source_reference": record.source_reference,
        "evidence_ids": [item.live_participant_id for item in record.evidence.all() if item.live_participant_id],
        "live_evidence_needs_review": getattr(record, "live_evidence_needs_review", False),
    }


@preview_endpoint("GET", "POST")
def attendance(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        month, end = _period(query.get("period_month"))
        employments = Employment.objects.filter(status_code=RecordStatus.CONFIRMED, hired_on__lt=end)
        employments = employments.filter(Q(left_on__isnull=True) | Q(left_on__gte=month))
        employments = employments.select_related("employee").order_by("employee__full_name", "id")[:MAX_ROWS]
        records = AttendanceMonth.objects.filter(period_month=month).select_related("employee", "employment")
        records = records.annotate(has_successor=Exists(AttendanceMonth.objects.filter(supersedes_id=OuterRef("pk"))))
        records = list(records.prefetch_related("evidence").order_by("employee__full_name", "-revision_no", "-id")[:MAX_ROWS])
        needs_review = stale_attendance_ids([
            row.pk for row in records if any(line.live_participant_id is not None for line in row.evidence.all())
        ])
        for row in records:
            row.live_evidence_needs_review = row.pk in needs_review
        return JsonResponse({
            "items": [_payload(row) for row in records],
            "employments": [{
                "id": row.pk, "employee_id": row.employee_id, "name": row.employee.full_name,
                "employee_no": row.employee_no, "hired_on": row.hired_on, "left_on": row.left_on,
            } for row in employments],
        })

    _query(request, set())
    payload = _body(request, {"employee_id", "employment_id", "period_month", "unit_code", "source_record_key", "source_version_key"}, {
        "required_units", "credited_units", "rest_units", "source_reference", "supersedes_id", "adjustment_reason", "evidence_ids",
    })
    month, _ = _period(payload["period_month"])
    ids = payload.get("evidence_ids", [])
    if not isinstance(ids, list) or len(ids) > 50:
        raise PreviewRequestError(400)
    ids = [_id(value) for value in ids]
    participants = LiveParticipant.objects.select_related("session").in_bulk(ids)
    if len(participants) != len(ids):
        raise PreviewRequestError(400)
    evidence = [AttendanceEvidenceInput(
        business_date=participants[value].session.business_date,
        live_participant_id=value,
        source=AttendanceSource("PM", str(value), str(participants[value].revision_no)),
    ) for value in ids]
    units = {field: _text(payload[field], 32) for field in ("required_units", "credited_units", "rest_units") if field in payload}
    try:
        record = record_attendance_month(
            employee_id=_id(payload["employee_id"]), employment_id=_id(payload["employment_id"]), period_month=month,
            unit_code=_text(payload["unit_code"], 32), evidence=evidence,
            source=AttendanceSource("MANUAL", _text(payload["source_record_key"], 128), _text(payload["source_version_key"], 64),
                                    reference=_text(payload["source_reference"], 255) if "source_reference" in payload else None),
            supersedes_id=_id(payload["supersedes_id"]) if "supersedes_id" in payload else None,
            adjustment_reason=_text(payload["adjustment_reason"], 2000) if "adjustment_reason" in payload else None,
            **units,
        )
    except AttendanceLiveEvidenceError as error:
        return JsonResponse({
            "attendance_validation": error.code,
            "stale_live_participant_ids": [error.participant_id] if error.participant_id is not None else [],
        })
    record.live_evidence_needs_review = bool(stale_attendance_live_participant_ids(record.pk))
    return JsonResponse(_payload(record), status=201)


@preview_endpoint("POST")
def confirm(request, record_id):
    _body(request, set())
    try:
        record = confirm_attendance_month(_id(record_id))
    except AttendanceLiveEvidenceError as error:
        return JsonResponse({"attendance_validation": error.code})
    record.live_evidence_needs_review = bool(stale_attendance_live_participant_ids(record.pk))
    return JsonResponse(_payload(record))


def _live_context(participant):
    if participant is None:
        return dict.fromkeys(("session_id", "session_key", "session_revision", "participant_revision", "project_name", "room_name", "role_code", "role_name"))
    session, member, role_code = participant.session, participant.member, participant.role_code
    return {
        "session_id": session.pk, "session_key": session.session_key,
        "session_revision": session.revision_no, "participant_revision": participant.revision_no,
        "project_name": session.project_version.project_name_snapshot, "room_name": session.project_room.room.name,
        "role_code": role_code,
        "role_name": member.role_name_snapshot if member is not None else ROOM_ROLE_NAMES.get(role_code, role_code),
    }


def _local_timestamp(value):
    # 直接序列化原始微秒，避免默认 JSON 编码将时刻截断至毫秒。
    return timezone.localtime(value, timezone.get_default_timezone()).isoformat() if value is not None else None


@preview_endpoint("GET")
def evidence_options(request):
    query = _query(request, {"period_month", "employment_id", "cursor"})
    month, _ = _period(query.get("period_month"))
    cursor = _query_identifier(query["cursor"]) if "cursor" in query else None
    rows, next_cursor = list_attendance_live_evidence(
        period_month=month, employment_id=_query_identifier(query.get("employment_id")), cursor=cursor,
    )
    items = []
    zone = timezone.get_default_timezone()
    for participant in rows:
        context = _live_context(participant)
        day = participant.session.business_date
        started_at = timezone.localtime(participant.joined_at, zone)
        ended_at = timezone.localtime(participant.left_at, zone)
        label = (
            f"{day} · {context['project_name']} · {context['room_name']} · {context['role_name']} · "
            f"{started_at:%m-%d %H:%M:%S} 至 {ended_at:%m-%d %H:%M:%S} · {context['session_key']}"
        )
        items.append({
            "id": participant.pk, **context, "business_date": day,
            "started_at": started_at.isoformat(), "ended_at": ended_at.isoformat(),
            "duration_seconds": participant.duration_seconds, "label": label,
        })
    return JsonResponse({"items": items, "next_cursor": next_cursor})


@preview_endpoint("GET")
def attendance_evidence(request, record_id):
    _query(request, set())
    record = get_attendance_evidence_version(_id(record_id))
    if record is None:
        raise PreviewRequestError(404)
    stale_ids = set(stale_attendance_live_participant_ids(record.pk))
    return JsonResponse({
        "id": record.pk, "employee_id": record.employee_id, "employment_id": record.employment_id,
        "period_month": record.period_month, "revision_no": record.revision_no, "status_code": record.status_code,
        "unit_code": record.unit_code, "required_units": _decimal_text(record.required_units),
        "credited_units": _decimal_text(record.credited_units), "rest_units": _decimal_text(record.rest_units),
        "items": [{
            "id": line.pk, "line_no": line.line_no, "live_participant_id": line.live_participant_id,
            "live_evidence_needs_review": line.live_participant_id in stale_ids,
            **_live_context(line.live_participant), "business_date": line.business_date,
            "started_at": _local_timestamp(line.started_at), "ended_at": _local_timestamp(line.ended_at),
            "duration_seconds": line.duration_seconds, "credited_units": _decimal_text(line.credited_units),
            "conversion_rule_snapshot": line.conversion_rule_snapshot, "source_system_code": line.source_system_code,
            "source_record_key": line.source_record_key, "source_version_key": line.source_version_key,
            "source_line_key": line.source_line_key, "source_reference": line.source_reference,
        } for line in record.evidence.all()],
    })


@preview_endpoint("GET")
def import_template(request):
    _query(request, set())
    return HttpResponse(
        "\ufeff" + ",".join(ATTENDANCE_IMPORT_COLUMNS) + "\r\n", content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="mboss-attendance-v1.csv"', "Cache-Control": "no-store"},
    )


@preview_endpoint("POST")
def import_columns(request):
    _query(request, set())
    payload = _body(request, {"csv_text"})
    columns = inspect_attendance_import_columns(payload["csv_text"])
    return JsonResponse({"columns": columns}, headers={"Cache-Control": "no-store"})


def _import_request(request, *, commit=False, workbook=False):
    _query(request, set())
    required = {"period_month", "source_record_key", "source_version_key"}
    if commit:
        required.add("preview_token")
    if workbook:
        payload = _body(request, required | {"workbook", "column_mapping"}, {"source_reference"}, max_bytes=WORKBOOK_JSON_BYTES)
        if not isinstance(payload["workbook"], dict):
            raise PreviewRequestError(400)
    else:
        payload = _body(request, required | {"csv_text"}, {"source_reference", "column_mapping"})
    if "column_mapping" in payload and payload["column_mapping"] is None:
        raise PreviewRequestError(400)
    month, _ = _period(payload["period_month"])
    inputs = {
        "period_month": month, "source_record_key": _text(payload["source_record_key"], 128),
        "source_version_key": _text(payload["source_version_key"], 64), "csv_text": payload.get("csv_text"),
        "source_reference": _text(payload["source_reference"], 255) if "source_reference" in payload else None,
        "column_mapping": payload.get("column_mapping"),
        "workbook": payload.get("workbook"),
    }
    if commit:
        report = commit_attendance_import(**inputs, preview_token=_text(payload["preview_token"], 64))
    else:
        report = preflight_attendance_import(**inputs)
    return JsonResponse(report, headers={"Cache-Control": "no-store"})


@preview_endpoint("POST")
def import_preflight(request, workbook=False):
    return _import_request(request, workbook=workbook)


@preview_endpoint("POST")
def import_commit(request, workbook=False):
    return _import_request(request, commit=True, workbook=workbook)


urlpatterns = [
    path("api/preview/attendance/", attendance),
    path("api/preview/attendance/evidence-options/", evidence_options),
    path("api/preview/attendance/<int:record_id>/evidence/", attendance_evidence),
    path("api/preview/attendance/<int:record_id>/confirm/", confirm),
    path("api/preview/attendance/import/template/", import_template),
    path("api/preview/attendance/import/columns/", import_columns),
    path("api/preview/attendance/import/preflight/", import_preflight),
    path("api/preview/attendance/import/commit/", import_commit),
    path("api/preview/attendance/import/workbook/preflight/", import_preflight, {"workbook": True}),
    path("api/preview/attendance/import/workbook/commit/", import_commit, {"workbook": True}),
]
