"""隔离预览的实播、来源读数、经营区间和个人归因入口。"""

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.urls import include, path
from django.utils import timezone

from apps.pm.models import (
    ConfirmationStatus, LiveParticipant, LiveSession, MetricCapture, PerformanceAttribution,
    ProjectMember, ProjectRoom, SessionMetric, Shift,
)
from apps.pm.services.metrics import (
    FUNNEL_SOURCE_SYSTEM, confirm_metric_capture, confirm_performance_attribution, confirm_session_metric,
    list_operating_reviews, record_metric_capture, record_performance_attribution, record_session_metric, revise_metric_capture,
    with_current_metric_capture, with_current_metric_capture_facts, with_current_session_metric,
)
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, discard_live_participant_revision, discard_live_session_revision,
    record_live_participant, record_live_session,
    revise_live_participant, revise_live_session,
)
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint,
)
from apps.pm.tests.schedule_preview_urls import _local_datetime


def _time(value):
    return timezone.localtime(value).isoformat() if value is not None else None


def _label_time(value):
    return timezone.localtime(value).strftime("%m-%d %H:%M")


def _fields(payload, names):
    return {name: _text(payload[name], 32) for name in names if name in payload}


def _choice(payload):
    value = payload["confirm"]
    if type(value) is not bool:
        raise PreviewRequestError(400)
    return value


def _result(record, confirm, operation):
    if confirm:
        record = operation(record.pk)
    return JsonResponse({"id": record.pk, "status_code": record.status_code}, status=201)


def _captured_rows(project_id):
    rows = MetricCapture.objects.filter(project_id=project_id, scope_code__in=(
        MetricCapture.Scope.SESSION, MetricCapture.Scope.ROOM_DAY, MetricCapture.Scope.PARTICIPANT,
    )).exclude(source_system_code=FUNNEL_SOURCE_SYSTEM)
    return rows.select_related("project_room__room").annotate(
        has_newer=Exists(MetricCapture.objects.filter(capture_key=OuterRef("capture_key"), revision_no__gt=OuterRef("revision_no"))),
        is_current=Exists(with_current_metric_capture(MetricCapture.objects.filter(pk=OuterRef("pk")))),
        is_fact_current=Exists(with_current_metric_capture_facts(MetricCapture.objects.filter(pk=OuterRef("pk")))),
    )


def _metric_rows(project_id):
    return SessionMetric.objects.filter(session__project_room__project_id=project_id).annotate(
        has_newer=Exists(SessionMetric.objects.filter(metric_key=OuterRef("metric_key"), revision_no__gt=OuterRef("revision_no"))),
        is_current=Exists(with_current_session_metric(SessionMetric.objects.filter(pk=OuterRef("pk")))),
        is_fact_current=Exists(with_current_live_sessions(LiveSession.objects.filter(pk=OuterRef("session_id")))),
    )


def _attribution_rows(project_id):
    return PerformanceAttribution.objects.filter(live_participant__session__project_room__project_id=project_id).select_related(
        "live_participant__employee",
    ).annotate(
        has_newer=Exists(PerformanceAttribution.objects.filter(
            live_participant_id=OuterRef("live_participant_id"), metric_key=OuterRef("metric_key"), revision_no__gt=OuterRef("revision_no"),
        )),
        is_fact_current=Exists(with_current_live_participants(LiveParticipant.objects.filter(pk=OuterRef("live_participant_id")))),
    )


def _live_state(row):
    return {
        "revision_no": row.revision_no, "supersedes_id": row.supersedes_id,
        "correction_reason": row.correction_reason, "is_current": row.is_current,
        "can_revise": row.is_current and not row.has_successor,
        "can_discard_revision": bool(row.supersedes_id and row.status_code == ConfirmationStatus.DRAFT),
    }


def _live_versions(rows, current):
    """列表保留历史版本，新的选择只使用当前确认事实。"""
    model = rows.model
    return rows.annotate(
        is_current=Exists(current(model.objects.filter(pk=OuterRef("pk")))),
        has_successor=Exists(model.objects.filter(supersedes_id=OuterRef("pk"))),
    )


def _session(row):
    return {"id": row.pk, "room_id": row.project_room_id, "business_date": row.business_date,
            "label": f"{row.project_room.room.name} · {_label_time(row.actual_start_at)}",
            **_live_state(row),
            "status_code": row.status_code, "actual_start_at": _time(row.actual_start_at),
            "actual_end_at": _time(row.actual_end_at), "can_confirm": row.status_code == ConfirmationStatus.DRAFT
            and row.business_date is not None and row.actual_end_at is not None}


def _participant(row):
    return {"id": row.pk, "session_id": row.session_id, "employee_id": row.employee_id,
            "label": f"{row.employee.full_name} · {_label_time(row.joined_at)}", "status_code": row.status_code,
            **_live_state(row), "joined_at": _time(row.joined_at), "left_at": _time(row.left_at),
            "member_id": row.member_id, "performance_share": _decimal_text(row.performance_share),
            "role_code": row.role_code, "can_confirm": row.status_code == ConfirmationStatus.DRAFT and row.member_id is not None
            and row.left_at is not None and row.session.status_code == ConfirmationStatus.CONFIRMED}


def _capture(row):
    label = f"{row.source_record_key} · V{row.revision_no}"
    if row.scope_code == MetricCapture.Scope.ROOM_DAY:
        label += f" · {row.project_room.room.name} · {row.business_date}"
    return {"id": row.pk, "session_id": row.session_id, "participant_id": row.live_participant_id,
            "room_id": row.project_room_id, "business_date": row.business_date, "scope_code": row.scope_code,
            "reading_kind_code": row.reading_kind_code, "label": label, "status_code": row.status_code,
            "source_system_code": row.source_system_code, "source_record_key": row.source_record_key,
            "source_line_key": row.source_line_key, "series_key": row.series_key, "captured_at": _time(row.captured_at),
            "coverage_start_at": _time(row.coverage_start_at), "coverage_end_at": _time(row.coverage_end_at),
            "can_confirm": row.status_code == ConfirmationStatus.DRAFT and not row.has_newer and row.is_fact_current,
            "can_correct": row.status_code != ConfirmationStatus.VOID and not row.has_newer and row.is_fact_current,
            "is_current": row.is_current,
            "gmv": _decimal_text(row.gmv), "gsv": _decimal_text(row.gsv), "ad_spend": _decimal_text(row.ad_spend)}


def _metric(row):
    return {"id": row.pk, "session_id": row.session_id, "status_code": row.status_code, "metric_key": row.metric_key,
            "label": f"{_label_time(row.interval_start_at)} – {_label_time(row.interval_end_at)} · V{row.revision_no}",
            "interval_start_at": _time(row.interval_start_at), "interval_end_at": _time(row.interval_end_at),
            "can_confirm": row.status_code == ConfirmationStatus.DRAFT and not row.has_newer and row.is_fact_current,
            "is_current": row.is_current,
            "is_latest": not row.has_newer, "end_capture_id": row.end_capture_id, "baseline_capture_id": row.baseline_capture_id,
            "gmv": _decimal_text(row.gmv), "gsv": _decimal_text(row.gsv), "roi": _decimal_text(row.roi),
            "roi_source_reference": (row.calculation_snapshot.get("roi_source") or {}).get("reference")}


def _attribution(row):
    return {"id": row.pk, "participant_id": row.live_participant_id, "session_id": row.live_participant.session_id,
            "status_code": row.status_code, "metric_key": row.metric_key, "session_metric_id": row.session_metric_id,
            "label": f"{row.live_participant.employee.full_name} · V{row.revision_no}",
            "can_confirm": row.status_code == ConfirmationStatus.DRAFT and not row.has_newer and row.is_fact_current,
            "is_latest": not row.has_newer, "method": row.attribution_method_code, "gsv": _decimal_text(row.attributed_gsv),
            "gmv_input": row.calculation_snapshot.get("gmv_input"), "ad_spend_input": row.calculation_snapshot.get("ad_spend_input"),
            "attribution_note": row.calculation_snapshot.get("note"), "gsv_source_id": row.gsv_source_capture_id}


def _review_list(project_id, groups):
    reviews = list_operating_reviews(project_id=project_id, limit=MAX_ROWS)
    records = {}
    for kind, (rows, serialize) in groups.items():
        ids = {identifier for category, affected, target, _ in reviews if category == kind
               for identifier in (affected, target) if identifier is not None}
        records[kind] = {row.pk: serialize(row) for row in rows.filter(pk__in=ids)}
    return [
        {"kind": kind, "affected_id": affected, "reason": reason, "affected_label": records[kind][affected]["label"],
         "record": records[kind].get(target)}
        for kind, affected, target, reason in reviews if affected in records[kind]
    ]


@preview_endpoint("GET")
def context(request):
    query = _query(request, {"project_id"})
    try:
        project_id = _id(int(query["project_id"]))
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None
    rooms = ProjectRoom.objects.filter(project_id=project_id, status_code=ConfirmationStatus.CONFIRMED)
    rooms = rooms.select_related("room").order_by("room__name", "id")[:MAX_ROWS]
    members = ProjectMember.objects.filter(project_id=project_id, project_room__isnull=False, status_code=ConfirmationStatus.CONFIRMED)
    members = members.select_related("employee").order_by("employee__full_name", "id")[:MAX_ROWS]
    shifts = Shift.objects.filter(project_room__project_id=project_id, status_code=Shift.Status.PUBLISHED)
    shifts = shifts.select_related("project_room__room").order_by("-planned_start_at", "-id")[:MAX_ROWS]
    sessions = _live_versions(LiveSession.objects.filter(project_room__project_id=project_id), with_current_live_sessions)
    sessions = sessions.select_related("project_room__room").order_by("-actual_start_at", "-id")[:MAX_ROWS]
    participants = _live_versions(
        LiveParticipant.objects.filter(session__project_room__project_id=project_id), with_current_live_participants,
    )
    participants = participants.select_related("employee", "session").order_by("-joined_at", "-id")[:MAX_ROWS]
    captures, metrics, attributions = _captured_rows(project_id), _metric_rows(project_id), _attribution_rows(project_id)
    return JsonResponse({
        "rooms": [{"id": room.pk, "name": room.room.name} for room in rooms],
        "members": [{"id": row.pk, "room_id": row.project_room_id, "employee_id": row.employee_id,
                     "name": row.employee.full_name, "role_code": row.role_code, "role_name": row.role_name_snapshot} for row in members],
        "shifts": [{"id": row.pk, "room_id": row.project_room_id,
                    "label": f"{row.business_date} · {row.project_room.room.name} · {row.shift_code} 班"} for row in shifts],
        "sessions": [_session(row) for row in sessions],
        "participants": [_participant(row) for row in participants],
        "captures": [_capture(row) for row in captures.order_by("-captured_at", "-id")[:MAX_ROWS]],
        "metrics": [_metric(row) for row in metrics.order_by("-interval_start_at", "-id")[:MAX_ROWS]],
        "attributions": [_attribution(row) for row in attributions.order_by("-id")[:MAX_ROWS]],
        "reviews": _review_list(project_id, {
            "captures": (captures, _capture), "metrics": (metrics, _metric), "attributions": (attributions, _attribution),
        }),
    })


@preview_endpoint("GET")
def session_choices(request):
    """按实播关联和业务日查询可复核的区间与来源，不受品牌首页最近记录截断影响。"""
    query = _query(request, {"project_id", "session_id"})
    try:
        project_id, session_id = (_id(int(query[field])) for field in ("project_id", "session_id"))
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None
    session = _live_versions(
        LiveSession.objects.select_related("project_room__room").filter(pk=session_id, project_room__project_id=project_id),
        with_current_live_sessions,
    ).filter(is_current=True).first()
    if session is None:
        raise PreviewRequestError(404)
    captures = _captured_rows(project_id).filter(
        Q(session_id=session_id) | Q(scope_code=MetricCapture.Scope.ROOM_DAY, project_room_id=session.project_room_id, business_date=session.business_date),
    ).filter(is_current=True).order_by("coverage_end_at", "id")
    metrics = _metric_rows(project_id).filter(session_id=session_id).order_by("-interval_start_at", "-revision_no")
    participants = _live_versions(
        LiveParticipant.objects.filter(session=session).select_related("employee", "session"), with_current_live_participants,
    ).filter(is_current=True)
    return JsonResponse({
        "session": _session(session), "captures": [_capture(row) for row in captures],
        "metrics": [_metric(row) for row in metrics.filter(Q(is_current=True) | Q(has_newer=False))],
        "participants": [_participant(row) for row in participants],
    })


@preview_endpoint("POST")
@transaction.atomic
def live_sessions(request):
    payload = _body(request, {"project_room_id", "session_key", "business_date", "actual_start_at", "actual_end_at", "confirm"}, {"planned_shift_id"})
    should_confirm = _choice(payload)
    record = record_live_session(
        project_room_id=_id(payload["project_room_id"]), session_key=_text(payload["session_key"], 64),
        planned_shift_id=_id(payload["planned_shift_id"]) if "planned_shift_id" in payload else None,
        business_date=_date(payload["business_date"]), actual_start_at=_local_datetime(payload["actual_start_at"]),
        actual_end_at=_local_datetime(payload["actual_end_at"]),
    )
    return _result(record, should_confirm, confirm_live_session)


@preview_endpoint("POST")
@transaction.atomic
def live_participants(request):
    payload = _body(request, {"session_id", "member_id", "joined_at", "left_at", "confirm"}, {"performance_share"})
    should_confirm = _choice(payload)
    member = ProjectMember.objects.filter(pk=_id(payload["member_id"]), status_code=ConfirmationStatus.CONFIRMED).first()
    if member is None:
        raise PreviewRequestError(400)
    record = record_live_participant(
        session_id=_id(payload["session_id"]), member_id=member.pk, employee_id=member.employee_id, role_code=member.role_code,
        joined_at=_local_datetime(payload["joined_at"]), left_at=_local_datetime(payload["left_at"]),
        **_fields(payload, ("performance_share",)),
    )
    return _result(record, should_confirm, confirm_live_participant)


@preview_endpoint("POST")
def live_session_revision(request, record_id):
    payload = _body(request, {"project_id", "business_date", "actual_start_at", "actual_end_at", "correction_reason"})
    if not LiveSession.objects.filter(pk=record_id, project_room__project_id=_id(payload["project_id"])).exists():
        raise PreviewRequestError(404)
    record = revise_live_session(
        record_id, business_date=_date(payload["business_date"]),
        actual_start_at=_local_datetime(payload["actual_start_at"]), actual_end_at=_local_datetime(payload["actual_end_at"]),
        correction_reason=_text(payload["correction_reason"], 2000),
    )
    return _result(record, False, confirm_live_session)


@preview_endpoint("POST")
def live_participant_revision(request, record_id):
    payload = _body(request, {"project_id", "member_id", "joined_at", "left_at", "correction_reason"}, {"performance_share"})
    if not LiveParticipant.objects.filter(pk=record_id, session__project_room__project_id=_id(payload["project_id"])).exists():
        raise PreviewRequestError(404)
    record = revise_live_participant(
        record_id, member_id=_id(payload["member_id"]), joined_at=_local_datetime(payload["joined_at"]),
        left_at=_local_datetime(payload["left_at"]), correction_reason=_text(payload["correction_reason"], 2000),
        **_fields(payload, ("performance_share",)),
    )
    return _result(record, False, confirm_live_participant)


@preview_endpoint("POST")
def discard_live_revision(request, record_id, collection):
    payload = _body(request, {"project_id"})
    model, project_field, operation = {
        "live-sessions": (LiveSession, "project_room__project_id", discard_live_session_revision),
        "live-participants": (LiveParticipant, "session__project_room__project_id", discard_live_participant_revision),
    }[collection]
    if not model.objects.filter(pk=record_id, **{project_field: _id(payload["project_id"])}).exists():
        raise PreviewRequestError(404)
    operation(record_id)
    return JsonResponse({"id": record_id})


@preview_endpoint("POST")
@transaction.atomic
def metric_captures(request):
    payload = _body(request, {"project_id", "source_version_key", "captured_at", "reading_kind_code", "confirm"}, {
        "scope_code", "project_room_id", "business_date", "session_id", "live_participant_id", "source_record_key",
        "coverage_start_at", "coverage_end_at", "series_key", "gmv", "gsv", "ad_spend", "supersedes_id", "correction_reason",
    })
    should_confirm = _choice(payload)
    project_id = _id(payload["project_id"])
    values = dict(
        project_id=project_id, source_version_key=_text(payload["source_version_key"], 64),
        captured_at=_local_datetime(payload["captured_at"]), reading_kind_code=_text(payload["reading_kind_code"], 32),
        coverage_start_at=_local_datetime(payload["coverage_start_at"]) if "coverage_start_at" in payload else None,
        coverage_end_at=_local_datetime(payload["coverage_end_at"]) if "coverage_end_at" in payload else None,
        series_key=_text(payload["series_key"], 128) if "series_key" in payload else None,
        **_fields(payload, ("gmv", "gsv", "ad_spend")),
    )
    scope = {field: _id(payload[field]) for field in ("project_room_id", "session_id", "live_participant_id") if field in payload}
    if "business_date" in payload:
        scope["business_date"] = _date(payload["business_date"])
    if "scope_code" in payload:
        scope["scope_code"] = _text(payload["scope_code"], 32)
    if "supersedes_id" in payload:
        original = MetricCapture.objects.filter(project_id=project_id, pk=_id(payload["supersedes_id"])).exclude(
            source_system_code=FUNNEL_SOURCE_SYSTEM,
        ).first()
        if original is None or "correction_reason" not in payload:
            raise PreviewRequestError(400)
        if "source_record_key" in payload and original.source_record_key != _text(payload["source_record_key"], 128).strip():
            raise PreviewRequestError(400)
        if any(getattr(original, field) != value for field, value in scope.items()):
            raise PreviewRequestError(400)
        record = revise_metric_capture(
            **values, capture_id=original.pk, correction_reason=_text(payload["correction_reason"], 4000),
        )
    else:
        if "source_record_key" not in payload or "correction_reason" in payload:
            raise PreviewRequestError(400)
        scope_code = scope.get("scope_code")
        if scope_code == MetricCapture.Scope.ROOM_DAY:
            if set(scope) != {"scope_code", "project_room_id", "business_date"}:
                raise PreviewRequestError(400)
        elif scope_code is None and "session_id" in scope:
            scope["scope_code"] = MetricCapture.Scope.PARTICIPANT if "live_participant_id" in scope else MetricCapture.Scope.SESSION
        else:
            raise PreviewRequestError(400)
        record = record_metric_capture(**values, **scope, source_record_key=_text(payload["source_record_key"], 128))
    return _result(record, should_confirm, confirm_metric_capture)


@preview_endpoint("POST")
@transaction.atomic
def session_metrics(request):
    payload = _body(request, {"session_id", "interval_start_at", "interval_end_at", "end_capture_id", "confirm"},
                    {"baseline_capture_id", "reported_roi", "roi_source_reference", "supersedes_id", "correction_reason"})
    should_confirm = _choice(payload)
    record = record_session_metric(
        session_id=_id(payload["session_id"]), interval_start_at=_local_datetime(payload["interval_start_at"]),
        interval_end_at=_local_datetime(payload["interval_end_at"]), end_capture_id=_id(payload["end_capture_id"]),
        baseline_capture_id=_id(payload["baseline_capture_id"]) if "baseline_capture_id" in payload else None,
        reported_roi=_text(payload["reported_roi"], 32) if "reported_roi" in payload else None,
        roi_source_reference=_text(payload["roi_source_reference"], 255) if "roi_source_reference" in payload else None,
        supersedes_id=_id(payload["supersedes_id"]) if "supersedes_id" in payload else None,
        correction_reason=_text(payload["correction_reason"], 4000) if "correction_reason" in payload else None,
    )
    return _result(record, should_confirm, confirm_session_metric)


@preview_endpoint("POST")
@transaction.atomic
def performance_attributions(request):
    payload = _body(request, {"live_participant_id", "session_metric_id", "attribution_method_code", "confirm"}, {
        "attributed_gmv", "attributed_ad_spend", "gsv_source_capture_id", "attribution_note", "supersedes_id", "correction_reason",
    })
    should_confirm = _choice(payload)
    record = record_performance_attribution(
        live_participant_id=_id(payload["live_participant_id"]), session_metric_id=_id(payload["session_metric_id"]),
        attribution_method_code=_text(payload["attribution_method_code"], 32),
        gsv_source_capture_id=_id(payload["gsv_source_capture_id"]) if "gsv_source_capture_id" in payload else None,
        attribution_note=_text(payload["attribution_note"], 4000) if "attribution_note" in payload else None,
        supersedes_id=_id(payload["supersedes_id"]) if "supersedes_id" in payload else None,
        correction_reason=_text(payload["correction_reason"], 4000) if "correction_reason" in payload else None,
        **_fields(payload, ("attributed_gmv", "attributed_ad_spend")),
    )
    return _result(record, should_confirm, confirm_performance_attribution)


CONFIRM_OPERATIONS = {
    "live-sessions": (LiveSession, "project_room__project_id", confirm_live_session),
    "live-participants": (LiveParticipant, "session__project_room__project_id", confirm_live_participant),
    "metric-captures": (MetricCapture, "project_id", confirm_metric_capture),
    "session-metrics": (SessionMetric, "session__project_room__project_id", confirm_session_metric),
    "performance-attributions": (
        PerformanceAttribution, "live_participant__session__project_room__project_id", confirm_performance_attribution,
    ),
}


@preview_endpoint("POST")
def confirm_record(request, record_id, collection):
    """在当前预览项目中确认一个已保存的记录。"""
    _query(request, set())
    payload = _body(request, {"project_id"})
    record_id = _id(record_id)
    model, project_path, operation = CONFIRM_OPERATIONS[collection]
    scope = model.objects.filter(pk=record_id, **{project_path: _id(payload["project_id"])})
    if model is MetricCapture:
        scope = scope.exclude(source_system_code=FUNNEL_SOURCE_SYSTEM)
    if not scope.exists():
        raise PreviewRequestError(404)
    record = operation(record_id)
    return JsonResponse({"id": record.pk, "status_code": record.status_code})


urlpatterns = [
    path("", include("apps.pm.tests.funnel_sources_preview_urls")),
    path("api/preview/operating/", context),
    path("api/preview/operating/session-choices/", session_choices),
    path("api/preview/live-sessions/", live_sessions),
    path("api/preview/live-participants/", live_participants),
    path("api/preview/live-sessions/<int:record_id>/revise/", live_session_revision),
    path("api/preview/live-participants/<int:record_id>/revise/", live_participant_revision),
    *[
        path(f"api/preview/{collection}/<int:record_id>/discard-revision/", discard_live_revision, {"collection": collection})
        for collection in ("live-sessions", "live-participants")
    ],
    path("api/preview/metric-captures/", metric_captures),
    path("api/preview/session-metrics/", session_metrics),
    path("api/preview/performance-attributions/", performance_attributions),
    *[
        path(f"api/preview/{collection}/<int:record_id>/confirm/", confirm_record, {"collection": collection})
        for collection in CONFIRM_OPERATIONS
    ],
]
