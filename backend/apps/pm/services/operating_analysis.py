"""按品牌与实播业务日汇总可复核的主播和直播间经营数据。"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.pm.metrics_models import MetricCapture, PerformanceAttribution, SessionMetric
from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession, Project
from apps.pm.services.business_days import scoped_live_sessions
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from kit.money import div, fmt, sum_money


CONFIRMED = ConfirmationStatus.CONFIRMED
MAX_PERIOD_DAYS = 93
MAX_FACTS = 5_000
ZERO_TIME = timedelta(0)
HOUR_MICROSECONDS = 3_600_000_000


@dataclass
class _Subject:
    """一个主播或物理直播间的确认时段、经营来源和待复核场次。"""

    name: str
    room_code: str | None = None
    activities: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    blockers: list = field(default_factory=list)
    room_sessions: dict = field(default_factory=dict)


def _bounded(query):
    rows = list(query[:MAX_FACTS + 1])
    if len(rows) > MAX_FACTS:
        raise ValidationError("所选范围内的经营事实过多，请缩短业务日期范围。")
    return rows


def _latest_confirmed(query, *key_fields):
    model = query.model
    newer = model.objects.filter(
        status_code=CONFIRMED, revision_no__gt=OuterRef("revision_no"),
        **{key: OuterRef(key) for key in key_fields},
    )
    return query.filter(status_code=CONFIRMED).filter(~Exists(newer))


def _newer_capture(field_name):
    return Exists(MetricCapture.objects.filter(
        capture_key=OuterRef(f"{field_name}__capture_key"), status_code=CONFIRMED,
        revision_no__gt=OuterRef(f"{field_name}__revision_no"),
    ))


def _intervals(windows):
    """累计确认窗口的并集，并显式报告原始时段的交叠。"""

    total, previous_end, overlaps = ZERO_TIME, None, False
    for start, end in sorted(windows):
        if previous_end is not None and start < previous_end:
            overlaps = True
            start = previous_end
        if start < end:
            total += end - start
            previous_end = end
    return total, overlaps


def _microseconds(duration):
    return duration // timedelta(microseconds=1)


def _seconds(duration):
    return Decimal(_microseconds(duration)).scaleb(-6)


def _capture_reference(capture):
    if capture is None:
        return None
    return {
        "id": capture.pk, "revision_no": capture.revision_no, "system": capture.source_system_code,
        "record_key": capture.source_record_key, "version_key": capture.source_version_key,
        "line_key": capture.source_line_key,
    }


def _observation(metric, metric_code, reason, attribution=None):
    """保留区间、归因与读数的精确版本供逐笔复核。"""

    if attribution is None:
        value = getattr(metric, metric_code.lower())
    else:
        value = getattr(attribution, f"attributed_{metric_code.lower()}")
    return {
        "session_id": metric.session_id,
        "start_at": metric.interval_start_at, "end_at": metric.interval_end_at,
        "metric_id": metric.pk, "metric_revision": metric.revision_no,
        "attribution_id": attribution.pk if attribution else None,
        "attribution_revision": attribution.revision_no if attribution else None,
        "baseline_capture": _capture_reference(metric.baseline_capture),
        "end_capture": _capture_reference(metric.end_capture),
        "personal_gsv_capture": _capture_reference(attribution.gsv_source_capture) if attribution else None,
        "amount": value,
        "status": reason or ("MISSING_VALUE" if value is None else "INCLUDED"),
    }


def _session_blocker(session, issue):
    return {
        "session_id": session.pk, "session_key": session.session_key, "project_room_id": session.project_room_id,
        "business_date": session.business_date, "start_at": session.actual_start_at, "end_at": session.actual_end_at,
        "status_code": session.status_code, "issue_code": issue,
    }


def _room_activities(project, first, last, subject_id):
    """纳入有效关联的物理直播间，并保留影响当前范围的已登记场次。"""
    groups = {}
    active_from, active_through = max(first, project.starts_on), min(last, project.ends_on or last)
    sessions = scoped_live_sessions(project, first, last)
    if active_from <= active_through:
        links = project.room_links.filter(status_code=CONFIRMED, valid_from__lte=active_through).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=active_from),
        )
        if subject_id is not None:
            links = links.filter(room_id=subject_id)
        for link in _bounded(links.select_related("room").order_by("pk")):
            groups.setdefault(link.room_id, _Subject(link.room.name, link.room.room_code))
    if subject_id is not None:
        sessions = sessions.filter(project_room__room_id=subject_id)
    for session in _bounded(sessions.select_related("project_room__room").order_by("pk")):
        room = session.project_room.room
        subject = groups.setdefault(room.pk, _Subject(room.name, room.room_code))
        if session.business_date is None:
            subject.blockers.append(_session_blocker(session, "UNASSIGNED_BUSINESS_DAY"))
        elif session.status_code != CONFIRMED or session.actual_end_at is None:
            subject.blockers.append(_session_blocker(session, "PENDING_SESSION"))
        else:
            subject.room_sessions[session.pk] = session
            subject.activities.append({
                "session_id": session.pk, "session_key": session.session_key, "participant_id": None,
                "room_name": room.name, "business_date": session.business_date,
                "start_at": session.actual_start_at, "end_at": session.actual_end_at,
            })
    return groups


def _host_activities(sessions, subject_id):
    groups = {}
    participants = with_current_live_participants(LiveParticipant.objects.filter(
        session__in=sessions, role_code="HOST", left_at__isnull=False,
    ))
    if subject_id is not None:
        participants = participants.filter(employee_id=subject_id)
    rows = _bounded(participants.select_related("employee", "session__project_room__room").order_by("pk"))
    for participant in rows:
        session = participant.session
        subject = groups.setdefault(participant.employee_id, _Subject(participant.employee.full_name))
        subject.activities.append({
            "session_id": session.pk, "session_key": session.session_key, "participant_id": participant.pk,
            "room_name": session.project_room.room.name, "business_date": session.business_date,
            "start_at": participant.joined_at, "end_at": participant.left_at,
        })
    return groups


def _attach_sources(groups, dimension, metric_code):
    session_ids = {activity["session_id"] for group in groups.values() for activity in group.activities}
    metrics = _latest_confirmed(SessionMetric.objects.filter(session_id__in=session_ids), "metric_key")
    metrics = metrics.select_related("baseline_capture", "end_capture", "session__project_room").annotate(
        baseline_superseded=_newer_capture("baseline_capture"),
        end_superseded=_newer_capture("end_capture"),
    )
    current = {row.pk: row for row in _bounded(metrics.order_by("pk"))}
    if dimension == "ROOM":
        for metric in current.values():
            reason = "SOURCE_SUPERSEDED" if metric.baseline_superseded or metric.end_superseded else None
            groups[metric.session.project_room.room_id].sources.append(_observation(metric, metric_code, reason))
        return

    participant_groups = {
        activity["participant_id"]: group for group in groups.values() for activity in group.activities
    }
    attributions = _latest_confirmed(
        PerformanceAttribution.objects.filter(live_participant_id__in=participant_groups),
        "live_participant_id", "metric_key",
    )
    attributions = attributions.select_related(
        "session_metric__baseline_capture", "session_metric__end_capture", "gsv_source_capture",
    ).annotate(gsv_superseded=_newer_capture("gsv_source_capture"))
    for attribution in _bounded(attributions.order_by("pk")):
        metric = current.get(attribution.session_metric_id)
        reason = None
        if metric is None:
            reason = "METRIC_SUPERSEDED"
        elif metric.baseline_superseded or metric.end_superseded or (metric_code == "GSV" and attribution.gsv_superseded):
            reason = "SOURCE_SUPERSEDED"
        group = participant_groups[attribution.live_participant_id]
        group.sources.append(_observation(metric or attribution.session_metric, metric_code, reason, attribution))


def _hourly(amount, duration):
    with localcontext() as calculation:
        calculation.prec = 48
        return div(amount * HOUR_MICROSECONDS, _microseconds(duration))


def _overlapping_sessions(rows):
    """返回彼此重叠的实际场次标识，起止相接的时段各自保留。"""
    overlaps = set()
    previous = None
    for row in sorted(rows, key=lambda entry: (entry["start_at"], entry["end_at"])):
        if previous is not None and row["start_at"] < previous["end_at"]:
            overlaps.update((previous["session_id"], row["session_id"]))
        if previous is None or row["end_at"] > previous["end_at"]:
            previous = row
    return overlaps


def _exclude_room_conflicts(group, included):
    """保留不受冲突影响的确认区间，冲突场次及来源继续供核对。"""
    overlap = _overlapping_sessions(group.activities) | _overlapping_sessions(included)
    for row in included:
        session = group.room_sessions[row["session_id"]]
        if row["start_at"] < session.actual_start_at or row["end_at"] > session.actual_end_at:
            overlap.add(session.pk)
    for session_id in sorted(overlap):
        group.blockers.append(_session_blocker(group.room_sessions[session_id], "OVERLAP"))
    for row in included:
        if row["session_id"] in overlap:
            row["status"] = "OVERLAP"
    return [row for row in included if row["status"] == "INCLUDED"], bool(overlap)


def _summarize(subject_id, group):
    active_time, active_overlap = _intervals((row["start_at"], row["end_at"]) for row in group.activities)
    included = [row for row in group.sources if row["status"] == "INCLUDED"]
    is_room = group.room_code is not None
    room_overlap = False
    if is_room:
        included, room_overlap = _exclude_room_conflicts(group, included)
    covered_time, source_overlap = _intervals((row["start_at"], row["end_at"]) for row in included)
    # 等长还不足以证明范围相同。并集的时长相等时，确认经营窗口没有落到实际时段之外。
    combined_time, _ = _intervals((row["start_at"], row["end_at"]) for row in group.activities + included)
    amount = sum_money(row["amount"] for row in included) if included and not source_overlap else None
    if room_overlap or active_overlap or source_overlap or combined_time > active_time:
        status = "OVERLAP"
    elif active_time > ZERO_TIME and covered_time == active_time and not group.blockers:
        status = "COMPLETE"
    else:
        status = "INCOMPLETE"
    item = {
        "id": subject_id, "name": group.name, "room_code": group.room_code,
        "activity_count": len(group.activities), "active_seconds": _seconds(active_time),
        "covered_seconds": _seconds(covered_time), "amount": amount,
        "hourly_amount": _hourly(amount, active_time) if status == "COMPLETE" else None,
        "status": status, "rank": None,
    }
    if is_room:
        issues = list(dict.fromkeys(row["issue_code"] for row in group.blockers))
        if not group.activities and not group.blockers:
            issues.append("NO_RECORDED_SESSION")
        elif status != "OVERLAP" and active_time > covered_time:
            issues.append("INCOMPLETE_COVERAGE")
        item.update(issues=issues, blocking_session_count=len(group.blockers))
    return item, active_time


def summarize_host_gmv(participants, attributions):
    """正式主播报表与单项目经营分析共用窗口覆盖、冲突及按精确时段计算小时均的规则。"""
    group = _Subject("")
    for segment in participants:
        group.activities.append({"start_at": segment.joined_at, "end_at": segment.left_at})
        for record in attributions.get(segment.pk, ()):
            if not record.current or record.attributed_gmv is None or record.member_id != segment.member_id:
                group.blockers.append(record.pk)
                continue
            metric = record.session_metric
            group.sources.append({"start_at": metric.interval_start_at, "end_at": metric.interval_end_at,
                                  "status": "INCLUDED", "amount": record.attributed_gmv})
    summary, _ = _summarize(participants[0].employee_id, group)
    complete = summary["status"] == "COMPLETE"
    return {"personal_gmv": fmt(summary["amount"]) if complete else None,
            "hourly_gmv": summary["hourly_amount"], "coverage": summary["status"], "hourly_rank": None}


@transaction.atomic
def get_operating_analysis(*, project_id, start_on, end_on, dimension, metric_code, order_code="NAME", subject_id=None):
    """以实播登记的业务日纳入整段，按选定品牌、维度及指标比较。

    仅完整覆盖且无交叠的对象具备小时均。范围小时均由这些对象的金额和时长加权得出。
    排序可选，选择小时均排序时以展示到分的数值使用密集排名。
    """

    if type(start_on) is not date or type(end_on) is not date or not 0 <= (end_on - start_on).days < MAX_PERIOD_DAYS:
        raise ValidationError("业务日期起止须有效且最多覆盖 93 天。")
    if dimension not in ("HOST", "ROOM") or metric_code not in ("GSV", "GMV") or order_code not in ("NAME", "HOURLY"):
        raise ValidationError("请选择支持的统计对象、指标和排序方式。")
    # 取数与实播、读数及归因确认共用项目锁，避免混读更正前后的版本。
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if project is None:
        return None
    if dimension == "ROOM":
        groups = _room_activities(project, start_on, end_on, subject_id)
    else:
        sessions = with_current_live_sessions(LiveSession.objects.filter(
            project_room__project=project, actual_end_at__isnull=False,
            business_date__range=(start_on, end_on),
        ))
        groups = _host_activities(sessions, subject_id)
    if subject_id is not None and subject_id not in groups:
        return None
    _attach_sources(groups, dimension, metric_code)
    if subject_id is not None:
        group = groups[subject_id]
        item, _ = _summarize(subject_id, group)
        detail = {"item": item, "activities": group.activities, "sources": group.sources}
        if dimension == "ROOM":
            detail["blockers"] = group.blockers
        return detail

    measured = [_summarize(key, group) for key, group in groups.items()]
    eligible = [(row, duration) for row, duration in measured if row["status"] == "COMPLETE"]
    benchmark = _hourly(
        sum_money(row["amount"] for row, _ in eligible),
        sum((duration for _, duration in eligible), ZERO_TIME),
    ) if eligible else None
    items = sorted((row for row, _ in measured), key=lambda row: (row["name"], row["id"]))
    if order_code == "HOURLY":
        ranked, pending = [], []
        for row in items:
            (ranked if row["hourly_amount"] is not None else pending).append(row)
        ranked.sort(key=lambda row: row["hourly_amount"], reverse=True)
        rank_by_value = {}
        for row in ranked:
            row["rank"] = rank_by_value.setdefault(row["hourly_amount"], len(rank_by_value) + 1)
        items = ranked + pending
    return {"items": items, "benchmark": benchmark, "eligible_count": len(eligible)}
