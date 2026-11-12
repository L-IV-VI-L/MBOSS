"""隔离回环预览中访问排班服务。"""

from datetime import datetime, time

from django.db.models import Exists, OuterRef
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.pm.models import ConfirmationStatus, ProjectMember, ProjectRoom, ScheduleNotification, ScheduleRelease, ScheduleReleaseItem, Shift, ShiftChange, ShiftTemplate
from apps.pm.services.operations import ROOM_ROLE_NAMES, record_project_member
from apps.pm.services.schedule_staffing import StaffingReviewError
from apps.pm.services.scheduling import (
    create_shift, get_shift_staffing_reviews, record_notification_result, release_schedule, review_shift_change,
    review_shift_staffing, revise_shift, save_shift_template, schedule_notification,
)
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint,
)


def _local_datetime(value):
    """表单按北京时间填写完整的开始和结束日期时刻。"""
    text = _text(value, 32)
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is not None or "T" not in text:
            raise ValueError
        return timezone.make_aware(parsed, timezone.get_default_timezone())
    except (ValueError, OverflowError):
        raise PreviewRequestError(400) from None


def _local_time(value):
    try:
        parsed = time.fromisoformat(_text(value, 16))
        if parsed.tzinfo is None:
            return parsed
    except ValueError:
        pass
    raise PreviewRequestError(400)


def _range(query):
    if not {"project_id", "date_from", "date_to"} <= query.keys():
        raise PreviewRequestError(400)
    try:
        project_id = _id(int(query["project_id"]))
    except ValueError:
        raise PreviewRequestError(400) from None
    start, end = _date(query["date_from"]), _date(query["date_to"])
    if not 0 <= (end - start).days <= 6:
        raise PreviewRequestError(400)
    return project_id, start, end


def _staffing_response(action, payload, *, status=200):
    """返回可复核的人事状态，避免回显输入或异常原文。"""
    try:
        return JsonResponse(payload(action()), status=status)
    except StaffingReviewError as error:
        review = error.staffing_review
        message = {
            "BLOCKED": "有员工的任用不能覆盖班次全时段，请调整人员或时段。",
            "REVIEW_REQUIRED": "请核对当前人员来源并填写复核说明。",
        }.get(review["status_code"], "人员来源已更新，请重新读取班次并核对。")
        return JsonResponse({"staffing_validation": True, "staffing_message": message, "staffing_review": review})


def _shift_payload(shift, staffing_review=None):
    people = list(shift.participants.all())
    return {
        "id": shift.pk,
        "room_id": shift.project_room_id,
        "room_name": shift.project_room.room.name,
        "business_date": shift.business_date,
        "shift_code": shift.shift_code,
        "start": timezone.localtime(shift.planned_start_at).isoformat(timespec="minutes"),
        "end": timezone.localtime(shift.planned_end_at).isoformat(timespec="minutes"),
        "status_code": shift.status_code,
        "was_published": getattr(shift, "was_published", False),
        "revision_no": shift.current_revision_no,
        "staffing_review": staffing_review,
        "participants": [{
            "employee_id": item.employee_id,
            "member_id": item.member_id,
            "employee_name": item.employee.full_name,
            "role_code": item.role_code,
            "role_name": ROOM_ROLE_NAMES.get(item.role_code, item.role_code),
            "performance_share": _decimal_text(item.performance_share),
        } for item in people],
    }


def _release_history(project_id, start, end):
    published = ScheduleRelease.objects.filter(project_id=project_id, status_code=ScheduleRelease.Status.PUBLISHED)
    newer = published.filter(release_code=OuterRef("release_code"), revision_no__gt=OuterRef("revision_no"))
    return list(published.filter(date_from__lte=end, date_to__gte=start).annotate(
        is_current=~Exists(newer),
    ).order_by("-published_at", "-pk").values(
        "id", "release_code", "revision_no", "date_from", "date_to", "published_at", "publish_note", "is_current",
    )[:MAX_ROWS])


def _project_query(request):
    query = _query(request, {"project_id"})
    try:
        return _id(int(query.get("project_id", "")))
    except ValueError:
        raise PreviewRequestError(400) from None


def _notification_payload(row):
    return {
        "id": row.pk, "release_id": row.release_id, "trigger_code": row.trigger_code, "channel_code": row.channel_code,
        "recipient_key": row.recipient_key, "scheduled_at": row.scheduled_at, "sent_at": row.sent_at,
        "attempt_count": row.attempt_count, "status_code": row.status_code,
        "external_message_key": row.external_message_key, "last_error": row.last_error,
    }


def _published_shift(row):
    snapshot = row.published_snapshot
    return {
        "id": row.shift_id, "revision_no": row.shift_revision_no,
        "room_name": snapshot["room_name"], "business_date": snapshot["business_date"], "shift_code": snapshot["shift_code"],
        "start_at": snapshot["planned_start_at"], "end_at": snapshot["planned_end_at"], "status_code": snapshot["status_code"],
        "staffing_review": snapshot.get("staffing_review"),
        "people": [{"name": item["employee_name"], "role_name": ROOM_ROLE_NAMES.get(item["role_code"], item["role_code"])}
                   for item in snapshot["participants"]],
    }


def _participants(values):
    if not isinstance(values, list) or not values or len(values) > 12:
        raise PreviewRequestError(400)
    result = []
    for value in values:
        if not isinstance(value, dict) or not {"employee_id", "role_code"} <= value.keys():
            raise PreviewRequestError(400)
        if value.keys() - {"employee_id", "role_code", "member_id", "performance_share"}:
            raise PreviewRequestError(400)
        entry = {"employee_id": _id(value["employee_id"]), "role_code": _text(value["role_code"], 32)}
        if value.get("member_id") is not None:
            entry["member_id"] = _id(value["member_id"])
        if value.get("performance_share") is not None:
            entry["performance_share"] = _text(value["performance_share"], 32)
        result.append(entry)
    return result


@preview_endpoint("GET", "POST")
def shifts(request):
    if request.method == "GET":
        project_id, start, end = _range(_query(request, {"project_id", "date_from", "date_to"}))
        records = Shift.objects.filter(project_room__project_id=project_id, business_date__range=(start, end))
        records = records.annotate(was_published=Exists(ScheduleReleaseItem.objects.filter(shift_id=OuterRef("pk"), release__status_code=ScheduleRelease.Status.PUBLISHED)))
        records = records.select_related("project_room__room").prefetch_related("participants__employee")
        records = list(records.order_by("business_date", "planned_start_at", "id")[:MAX_ROWS])
        staffing = get_shift_staffing_reviews(records)
        shifts = [_shift_payload(item, staffing.get(item.pk)) for item in records]
        rooms = ProjectRoom.objects.filter(project_id=project_id, status_code=ConfirmationStatus.CONFIRMED)
        rooms = rooms.select_related("room").order_by("room__room_code", "id")[:MAX_ROWS]
        room_ids = [room.pk for room in rooms]
        templates = ShiftTemplate.objects.filter(project_room_id__in=room_ids, is_active=True).order_by("shift_code", "id")
        members = ProjectMember.objects.filter(project_room_id__in=room_ids, status_code=ConfirmationStatus.CONFIRMED)
        members = members.select_related("employee").order_by("employee__full_name", "role_code", "id")
        releases = ScheduleRelease.objects.filter(project_id=project_id, date_from=start, date_to=end)
        release = releases.order_by("-published_at", "-id").values("id", "release_code", "revision_no", "published_at").first()
        changes = ShiftChange.objects.filter(
            shift__project_room__project_id=project_id, shift__business_date__range=(start, end),
            review_status_code=ShiftChange.Review.PENDING,
        ).order_by("-id").values("id", "shift_id", "reason", "revision_no")[:MAX_ROWS]
        return JsonResponse({
            "items": shifts, "release": release, "pending_changes": list(changes),
            "release_history": _release_history(project_id, start, end),
            "rooms": [{"id": room.pk, "name": room.room.name, "valid_from": room.valid_from, "valid_to": room.valid_to} for room in rooms],
            "members": [{
                "id": member.pk, "room_id": member.project_room_id, "employee_id": member.employee_id,
                "name": member.employee.full_name, "role_code": member.role_code,
                "role_name": member.role_name_snapshot, "valid_from": member.valid_from, "valid_to": member.valid_to,
            } for member in members[:MAX_ROWS]],
            "templates": list(templates.values(
                "id", "project_room_id", "shift_code", "start_time", "end_time", "end_day_offset", "valid_from", "valid_to",
            )[:MAX_ROWS]),
        })

    _query(request, set())
    payload = _body(request, {"project_room_id", "shift_key", "business_date", "participants"}, {
        "template_id", "shift_code", "planned_start_at", "planned_end_at",
    })
    return _staffing_response(lambda: create_shift(
        project_room_id=_id(payload["project_room_id"]), shift_key=_text(payload["shift_key"], 64),
        business_date=_date(payload["business_date"]), participants=_participants(payload["participants"]),
        template_id=_id(payload["template_id"]) if "template_id" in payload else None,
        shift_code=_text(payload["shift_code"], 32) if "shift_code" in payload else None,
        planned_start_at=_local_datetime(payload["planned_start_at"]) if "planned_start_at" in payload else None,
        planned_end_at=_local_datetime(payload["planned_end_at"]) if "planned_end_at" in payload else None,
    ), _shift_payload, status=201)


@preview_endpoint("POST")
def room_members(request):
    payload = _body(request, {"project_id", "project_room_id", "employee_id", "role_code", "valid_from"}, {"valid_to"})
    entry = record_project_member(
        project_id=_id(payload["project_id"]), project_room_id=_id(payload["project_room_id"]),
        employee_id=_id(payload["employee_id"]), role_code=_text(payload["role_code"], 32),
        valid_from=_date(payload["valid_from"]), valid_to=_date(payload["valid_to"]) if payload.get("valid_to") else None,
    )
    return JsonResponse({"id": entry.pk}, status=201)


@preview_endpoint("POST")
def templates(request):
    payload = _body(request, {"project_room_id", "shift_code", "start_time", "end_time", "valid_from", "end_day_offset"}, {"valid_to"})
    if type(payload["end_day_offset"]) is not int or payload["end_day_offset"] not in (0, 1):
        raise PreviewRequestError(400)
    entry = save_shift_template(
        project_room_id=_id(payload["project_room_id"]), shift_code=_text(payload["shift_code"], 32),
        start_time=_local_time(payload["start_time"]), end_time=_local_time(payload["end_time"]),
        valid_from=_date(payload["valid_from"]), end_day_offset=payload["end_day_offset"],
        valid_to=_date(payload["valid_to"]) if payload.get("valid_to") else None,
    )
    return JsonResponse({"id": entry.pk}, status=201)


@preview_endpoint("POST")
def revisions(request, shift_id):
    payload = _body(request, {"base_revision_no", "reason"}, {
        "planned_start_at", "planned_end_at", "participants", "cancel", "staffing_fingerprint", "staffing_reason",
    })
    cancel = payload.get("cancel", False)
    if type(cancel) is not bool:
        raise PreviewRequestError(400)
    return _staffing_response(lambda: revise_shift(
        shift_id=_id(shift_id), base_revision_no=_id(payload["base_revision_no"]),
        reason=_text(payload["reason"], 2000), cancel=cancel,
        planned_start_at=_local_datetime(payload["planned_start_at"]) if "planned_start_at" in payload else None,
        planned_end_at=_local_datetime(payload["planned_end_at"]) if "planned_end_at" in payload else None,
        participants=_participants(payload["participants"]) if "participants" in payload else None,
        staffing_fingerprint=_text(payload["staffing_fingerprint"], 64) if "staffing_fingerprint" in payload else None,
        staffing_reason=_text(payload["staffing_reason"], 2000) if "staffing_reason" in payload else None,
    ), lambda change: {"id": change.pk, "review_status_code": change.review_status_code}, status=201)


@preview_endpoint("POST")
def staffing_review(request, shift_id):
    """复核原班次的人员来源，返回新确认的班次修订。"""
    _query(request, set())
    payload = _body(request, {"base_revision_no", "fingerprint", "reason"})
    return _staffing_response(lambda: review_shift_staffing(
        shift_id=_id(shift_id), base_revision_no=_id(payload["base_revision_no"]),
        fingerprint=_text(payload["fingerprint"], 64), reason=_text(payload["reason"], 2000),
    ), lambda change: {"id": change.pk, "revision_no": change.revision_no}, status=201)


@preview_endpoint("POST")
def review(request, change_id):
    payload = _body(request, {"approve", "review_note"})
    if type(payload["approve"]) is not bool:
        raise PreviewRequestError(400)
    return _staffing_response(lambda: review_shift_change(
        change_id=_id(change_id), approve=payload["approve"], review_note=_text(payload["review_note"], 2000),
    ), lambda change: {"id": change.pk, "review_status_code": change.review_status_code})


@preview_endpoint("POST")
def releases(request):
    payload = _body(request, {"project_id", "release_code", "date_from", "date_to", "shifts", "base_revision_no"}, {"publish_note"})
    selected = payload["shifts"]
    base = payload["base_revision_no"]
    if not isinstance(selected, list) or not 1 <= len(selected) <= MAX_ROWS or type(base) is not int or base < 0:
        raise PreviewRequestError(400)
    revisions = {}
    for row in selected:
        if not isinstance(row, dict) or set(row) != {"id", "revision_no"} or _id(row["id"]) in revisions:
            raise PreviewRequestError(400)
        revisions[row["id"]] = _id(row["revision_no"])
    return _staffing_response(lambda: release_schedule(
        project_id=_id(payload["project_id"]), release_code=_text(payload["release_code"], 64),
        date_from=_date(payload["date_from"]), date_to=_date(payload["date_to"]),
        shift_revisions=revisions, base_revision_no=base,
        publish_note=_text(payload["publish_note"], 2000, blank=True) if "publish_note" in payload else None,
    ), lambda release: {"id": release.pk, "revision_no": release.revision_no}, status=201)


@preview_endpoint("GET", "POST")
def notifications(request, release_id):
    project_id = _project_query(request)
    release = ScheduleRelease.objects.filter(
        pk=_id(release_id), project_id=project_id, status_code=ScheduleRelease.Status.PUBLISHED,
    ).first()
    if release is None:
        raise PreviewRequestError(404)
    if request.method == "GET":
        return JsonResponse({
            "items": [_notification_payload(row) for row in release.notifications.order_by("-id")[:MAX_ROWS]],
            "published_shifts": [_published_shift(row) for row in release.items.order_by("pk")[:MAX_ROWS]],
        })
    payload = _body(request, {"trigger_code", "channel_code", "recipient_key", "scheduled_at"})
    notification = schedule_notification(
        release_id=release.pk, trigger_code=_text(payload["trigger_code"], 32),
        channel_code=_text(payload["channel_code"], 32), recipient_key=_text(payload["recipient_key"], 128),
        scheduled_at=_local_datetime(payload["scheduled_at"]),
    )
    return JsonResponse(_notification_payload(notification), status=201)


@preview_endpoint("POST")
def notification_receipt(request, notification_id):
    project_id = _project_query(request)
    if not ScheduleNotification.objects.filter(
        pk=_id(notification_id), release__project_id=project_id, release__status_code=ScheduleRelease.Status.PUBLISHED,
    ).exists():
        raise PreviewRequestError(404)
    payload = _body(request, {"attempt_no", "status_code"}, {"sent_at", "external_message_key", "last_error"})
    row = record_notification_result(
        notification_id=notification_id, attempt_no=payload["attempt_no"], status_code=_text(payload["status_code"], 32),
        sent_at=_local_datetime(payload["sent_at"]) if "sent_at" in payload else None,
        external_message_key=_text(payload["external_message_key"], 128) if "external_message_key" in payload else None,
        last_error=_text(payload["last_error"], 256) if "last_error" in payload else None,
    )
    return JsonResponse(_notification_payload(row))


urlpatterns = [
    path("api/preview/shifts/", shifts),
    path("api/preview/schedule-room-members/", room_members),
    path("api/preview/shift-templates/", templates),
    path("api/preview/shifts/<int:shift_id>/revision/", revisions),
    path("api/preview/shifts/<int:shift_id>/staffing-review/", staffing_review),
    path("api/preview/shift-changes/<int:change_id>/review/", review),
    path("api/preview/schedule-releases/", releases),
    path("api/preview/schedule-releases/<int:release_id>/notifications/", notifications),
    path("api/preview/schedule-notifications/<int:notification_id>/receipt/", notification_receipt),
]
