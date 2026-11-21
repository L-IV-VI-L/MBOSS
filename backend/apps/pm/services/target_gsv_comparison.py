"""对照确认月目标及明确业务日或冻结关系内的当前确认实播 GSV。"""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date
from decimal import localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.pm.metrics_models import MetricCapture, PerformanceAttribution, SessionMetric
from apps.pm.models import ConfirmationStatus, LiveParticipant, Project
from apps.pm.project_lifecycle_models import TargetBreakdown
from apps.pm.services.business_days import (
    INITIAL_PENDING, business_day_review_snapshot, latest_business_day_reviews, scoped_live_sessions, unassigned_sessions_by_day,
)
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.pm.services.metrics import with_current_performance_attribution, with_current_session_metric
from apps.pm.services.operating_analysis import _bounded, _intervals
from apps.pm.services.project_lifecycle import _scope_weight_candidates
from apps.pm.services.project_overview import gsv_completion_percent
from kit.money import sum_money


CONFIRMED = ConfirmationStatus.CONFIRMED
ROOM = TargetBreakdown.Scope.ROOM
EMPLOYEE = TargetBreakdown.Scope.EMPLOYEE
DAY = TargetBreakdown.Scope.DAY
SCOPE_FIELDS = (
    "project_room_id", "room_id", "member_id", "employee_id", "role_code", "valid_from", "valid_to",
    "room_valid_from", "room_valid_to", "overlap_from", "overlap_through",
)


def _frozen_items(target, dimension):
    items = defaultdict(list)
    for adoption in target.original_budget_payload.get("scope_weight_suggestions", []):
        evidence = adoption["evidence"]
        if evidence["basis"]["scope_code"] == dimension:
            for item in evidence["items"]:
                items[item["object_id"]].append(item)
    return items


def _scope(line, dimension, frozen, candidates, duplicated):
    if duplicated or len(frozen) > 1:
        return None, "SCOPE_NON_UNIQUE"
    if not frozen:
        return None, "SCOPE_EVIDENCE_MISSING"
    proof = frozen[0]
    object_id = line.project_room_id if dimension == ROOM else line.member_id
    current = next((row for row in candidates if row["object_id"] == object_id), None)
    if current is None or any(current.get(field) != proof.get(field) for field in SCOPE_FIELDS):
        return None, "SCOPE_CHANGED"
    if dimension == EMPLOYEE and (current["role_code"] != "HOST" or current["project_room_id"] is None):
        return None, "UNSUPPORTED_PERSONAL_SCOPE"
    if dimension == ROOM:
        alternatives = [row for row in candidates if row["room_id"] == current["room_id"]]
    else:
        # 建档的项目级主播名单不能承接实播参与。其他实际房间关系或管理角色需要人工核对。
        alternatives = [row for row in candidates if row["employee_id"] == current["employee_id"]
                        and (row["project_room_id"] is not None or row["role_code"] != "HOST")]
    if len(alternatives) != 1:
        return None, "SCOPE_NON_UNIQUE"
    return proof, None


def _evidence(metric, capture, attribution=None):
    return {
        "session_id": metric.session_id, "metric_id": metric.pk, "metric_revision": metric.revision_no,
        "live_participant_id": attribution.live_participant_id if attribution else None,
        "attribution_id": attribution.pk if attribution else None,
        "attribution_revision": attribution.revision_no if attribution else None,
        "gsv_capture_id": capture.pk, "gsv_capture_revision": capture.revision_no,
        "start_at": metric.interval_start_at, "end_at": metric.interval_end_at,
    }


def _room_sources(session_ids):
    rows = with_current_session_metric(SessionMetric.objects.filter(
        session_id__in=session_ids, gsv__isnull=False, baseline_capture_id__isnull=True,
        end_capture__reading_kind_code=MetricCapture.ReadingKind.INTERVAL,
    )).select_related("end_capture", "session").order_by("pk")
    result = defaultdict(list)
    for row in _bounded(rows):
        capture, session = row.end_capture, row.session
        same_scope = (capture.scope_code == MetricCapture.Scope.SESSION and capture.session_id == session.pk
                      or capture.scope_code == MetricCapture.Scope.ROOM_DAY and capture.business_date == session.business_date)
        if same_scope and (capture.project_room_id, capture.coverage_start_at, capture.coverage_end_at, capture.gsv) == (
            session.project_room_id, row.interval_start_at, row.interval_end_at, row.gsv,
        ):
            result[row.session_id].append((_evidence(row, capture), row.gsv))
    return result


def _personal_sources(participant_ids):
    rows = with_current_performance_attribution(PerformanceAttribution.objects.filter(
        live_participant_id__in=participant_ids, attributed_gsv__isnull=False, gsv_source_capture__isnull=False,
        gsv_source_capture__scope_code=MetricCapture.Scope.PARTICIPANT,
        gsv_source_capture__reading_kind_code=MetricCapture.ReadingKind.INTERVAL,
    )).select_related("session_metric", "gsv_source_capture").order_by("pk")
    result = defaultdict(list)
    for row in _bounded(rows):
        capture, metric = row.gsv_source_capture, row.session_metric
        if (capture.live_participant_id, capture.session_id, capture.coverage_start_at, capture.coverage_end_at, capture.gsv) != (
            row.live_participant_id, metric.session_id, metric.interval_start_at, metric.interval_end_at, row.attributed_gsv,
        ):
            continue
        result[row.live_participant_id].append((_evidence(metric, capture, row), row.attributed_gsv))
    return result


def _in_window(session, first, last, unassigned):
    if session.business_date is not None:
        return first <= session.business_date <= last
    return any(first <= day <= last for day in unassigned[session.pk])


def _ready_session(session):
    return session.status_code == CONFIRMED and session.business_date is not None and session.actual_end_at is not None


def _coverage(activities, sources):
    """分活动检查来源时段，最后对对象整体去重并核对实播范围。"""
    if not activities:
        return None, [], "NO_CONFIRMED_ACTIVITY"
    observations = [entry for activity_id, _, _ in activities for entry in sources[activity_id]]
    evidence = [proof for proof, _ in observations]
    incomplete = False
    for activity_id, start, end in activities:
        entries = sources[activity_id]
        windows = [(proof["start_at"], proof["end_at"]) for proof, _ in entries]
        duration, overlaps = _intervals(windows)
        if overlaps or any(left < start or right > end or left >= right for left, right in windows):
            return None, evidence, "OVERLAP"
        incomplete = incomplete or duration != end - start
    _, overlaps = _intervals((start, end) for _, start, end in activities)
    if overlaps or len({proof["gsv_capture_id"] for proof, _ in observations}) != len(observations):
        return None, evidence, "OVERLAP"
    if not observations:
        return None, [], "NO_GSV_SOURCE"
    subtotal = _sum_gsv(value for _, value in observations)
    return subtotal, evidence, "INCOMPLETE_COVERAGE" if incomplete else None


def _sum_gsv(values):
    with localcontext() as calculation:
        calculation.prec = 48
        return sum_money(values)


def _read_activity(dimension, proof, sessions, participants, unassigned, sources):
    first, last = (date.fromisoformat(proof[field]) for field in ("overlap_from", "overlap_through"))
    selected_link = proof["project_room_id"]
    session_by_id = {row.pk: row for row in sessions}
    same_room = [row for row in sessions if row.project_room_id == selected_link]
    scoped = [row for row in same_room if _in_window(row, first, last, unassigned)]
    ready = {row.pk: row for row in scoped if _ready_session(row)}
    blocking_sessions = {row.pk for row in scoped if row.pk not in ready}
    blocking_participants = []
    issues = []
    if dimension == ROOM:
        activities = [(row.pk, row.actual_start_at, row.actual_end_at) for row in ready.values()]
        activity_session_ids, participant_ids = list(ready), []
        if any(row.business_date is not None and row.pk not in ready and row.pk not in blocking_sessions for row in same_room):
            issues.append("SCOPE_CHANGED")
    else:
        activities, activity_session_ids, participant_ids = [], [], []
        for participant in participants:
            session = session_by_id[participant.session_id]
            if participant.member_id != proof["member_id"] or participant.role_code != "HOST" or session.project_room_id != selected_link:
                if participant.status_code == CONFIRMED:
                    issues.append("SCOPE_NON_UNIQUE")
                else:
                    blocking_participants.append(participant.pk)
                continue
            if session.pk not in ready:
                if session.pk not in blocking_sessions and session.business_date is not None:
                    issues.append("SCOPE_CHANGED")
                else:
                    blocking_participants.append(participant.pk)
                continue
            if participant.status_code != CONFIRMED or participant.left_at is None:
                blocking_participants.append(participant.pk)
                continue
            activities.append((participant.pk, participant.joined_at, participant.left_at))
            activity_session_ids.append(session.pk)
            participant_ids.append(participant.pk)
    if blocking_sessions or blocking_participants:
        issues.append("PENDING_ACTIVITY")
    subtotal, observations, coverage_issue = _coverage(activities, sources)
    if coverage_issue is not None:
        issues.append(coverage_issue)
    evidence = {"session_ids": sorted(set(activity_session_ids)), "participant_ids": sorted(participant_ids),
                "blocking_session_ids": sorted(blocking_sessions), "blocking_participant_ids": sorted(blocking_participants),
                "sources": observations}
    return subtotal, evidence, list(dict.fromkeys(issues))


def _result_row(line, dimension, proof, scope_issue, sessions, participants, unassigned, sources):
    link = line.project_room if dimension == ROOM else line.member.project_room
    selected = line.project_room if dimension == ROOM else line.member
    label = proof["label"] if proof else link.room.name if dimension == ROOM else selected.employee.full_name
    row = {
        "id": line.pk, "object_id": selected.pk, "project_room_id": link.pk if link else None,
        "room_id": link.room_id if link else None, "member_id": line.member_id,
        "employee_id": line.member.employee_id if line.member_id else None, "label": label,
        "overlap_from": proof["overlap_from"] if proof else None, "overlap_through": proof["overlap_through"] if proof else None,
        "target_gsv": line.target_value, "confirmed_gsv_subtotal": None, "actual_gsv": None, "completion_percent": None,
        "evidence": {"session_ids": [], "participant_ids": [], "blocking_session_ids": [], "blocking_participant_ids": [], "sources": []},
    }
    if scope_issue is None:
        subtotal, evidence, issues = _read_activity(dimension, proof, sessions, participants, unassigned, sources)
        row.update(confirmed_gsv_subtotal=subtotal, evidence=evidence)
    else:
        issues = [scope_issue]
    return _finish_row(row, issues)


def _finish_row(row, issues):
    target_value = row["target_gsv"]
    if not issues:
        row["actual_gsv"] = row["confirmed_gsv_subtotal"]
        row["completion_percent"] = gsv_completion_percent(row["actual_gsv"], target_value)
    if target_value is None:
        issues.append("TARGET_VALUE_MISSING")
    elif target_value == 0:
        issues.append("TARGET_ZERO")
    row.update(issues=issues, status_code=issues[0] if issues else "COMPLETE")
    return row


def _day_target_scope(target, project, day, duplicated):
    if duplicated:
        return "SCOPE_NON_UNIQUE", None
    if day.replace(day=1) != target.period_month or day < project.starts_on or (project.ends_on and day > project.ends_on):
        return "SCOPE_CHANGED", None
    adoption = target.original_budget_payload.get("day_weight_suggestion")
    if adoption is None:
        return None, "MANUAL"
    dates = [row["business_date"] for row in adoption["evidence"]["basis"]["day_weights"]]
    matches = dates.count(day.isoformat())
    if matches > 1:
        return "SCOPE_NON_UNIQUE", None
    if not matches:
        return "SCOPE_EVIDENCE_MISSING", None
    return None, "DAY_WEIGHT"


def _day_activity(sessions, sources, review):
    """同日每间物理直播间独立核对，允许不同房间在同一时段实播。"""
    by_room = defaultdict(list)
    for session in sessions:
        by_room[session.project_room.room_id].append(session)
    activity_ids, blockers, rooms, observations, subtotals, adopted_capture_ids = [], [], [], [], [], []
    coverage_issues = set()
    for room_id, records in sorted(by_room.items()):
        room_name = records[0].project_room.room.name
        ready = [row for row in records if _ready_session(row)]
        room_blockers = [row.pk for row in records if not _ready_session(row)]
        activities = [(row.pk, row.actual_start_at, row.actual_end_at) for row in ready]
        subtotal, proofs, issue = _coverage(activities, sources)
        activity_ids.extend(row.pk for row in ready)
        blockers.extend(room_blockers)
        rooms.append({"room_id": room_id, "room_name": room_name, "project_room_ids": sorted({row.project_room_id for row in records}),
                      "session_ids": sorted(row.pk for row in ready), "blocking_session_ids": sorted(room_blockers),
                      "status_code": "PENDING_ACTIVITY" if room_blockers else issue or "COMPLETE"})
        observations.extend({**proof, "room_id": room_id, "room_name": room_name} for proof in proofs)
        if subtotal is not None:
            subtotals.append(subtotal)
            adopted_capture_ids.extend(proof["gsv_capture_id"] for proof in proofs)
        if issue is not None:
            coverage_issues.add(issue)
    absence = business_day_review_snapshot(review, sorted(row.pk for row in sessions)) if review is not None else None
    issues = ["PENDING_ACTIVITY"] if blockers else []
    subtotal = _sum_gsv(subtotals) if subtotals else None
    repeated_source = len(set(adopted_capture_ids)) != len(adopted_capture_ids)
    if repeated_source:
        subtotal = None
        coverage_issues.add("OVERLAP")
    if "OVERLAP" in coverage_issues:
        issues.append("OVERLAP")
    if not activity_ids:
        issues.append("NO_LIVE_CONFIRMED" if absence and absence["status_code"] == "CONFIRMED" else "NO_CONFIRMED_ACTIVITY")
    elif not observations:
        issues.append("NO_GSV_SOURCE")
    elif coverage_issues & {"NO_CONFIRMED_ACTIVITY", "NO_GSV_SOURCE", "INCOMPLETE_COVERAGE"}:
        issues.append("INCOMPLETE_COVERAGE")
    return subtotal, {
        "session_ids": sorted(activity_ids), "participant_ids": [], "blocking_session_ids": sorted(blockers),
        "blocking_participant_ids": [], "sources": observations, "rooms": rooms, "no_live_review": absence,
    }, issues


def _day_results(project, target, lines):
    counts = Counter(line.business_date for line in lines)
    scopes = [(line, *_day_target_scope(target, project, line.business_date, counts[line.business_date] > 1)) for line in lines]
    dates = {line.business_date for line, issue, _ in scopes if issue is None}
    by_day, sources, reviews = defaultdict(list), defaultdict(list), {}
    if dates:
        first, last = min(dates), max(dates)
        sessions = _bounded(scoped_live_sessions(project, first, last).filter(
            Q(business_date__in=dates) | Q(business_date__isnull=True),
        ).select_related("project_room__room").order_by("pk"))
        unassigned = {row.pk: row for row in sessions if row.business_date is None}
        for row in sessions:
            if row.business_date is not None:
                by_day[row.business_date].append(row)
        for day, ids in unassigned_sessions_by_day(list(unassigned.values()), first, last).items():
            if day in dates:
                by_day[day].extend(unassigned[identifier] for identifier in ids)
        sources = _room_sources([row.pk for row in sessions if _ready_session(row)])
        reviews = {row.business_date: row for row in latest_business_day_reviews(project, first, last).filter(business_date__in=dates)}
    items = []
    for line, issue, basis_code in scopes:
        business_date = line.business_date.isoformat()
        row = {"id": line.pk, "object_id": line.pk, "business_date": business_date, "label": business_date,
               "project_room_id": None, "room_id": None, "member_id": None, "employee_id": None,
               "overlap_from": business_date, "overlap_through": business_date, "target_gsv": line.target_value,
               "confirmed_gsv_subtotal": None, "actual_gsv": None, "completion_percent": None,
               "evidence": {"session_ids": [], "participant_ids": [], "blocking_session_ids": [], "blocking_participant_ids": [],
                            "sources": [], "rooms": [], "no_live_review": None, "target_basis_code": basis_code}}
        if issue is None:
            subtotal, evidence, issues = _day_activity(by_day[line.business_date], sources, reviews.get(line.business_date))
            row["confirmed_gsv_subtotal"] = subtotal
            row["evidence"].update(evidence)
        else:
            issues = [issue]
        items.append(_finish_row(row, issues))
    return items


@transaction.atomic
def get_target_gsv_comparison(*, project_id, period_month, dimension):
    """查询业务日、房间或主播目标与确认实播区间的对照。"""
    if type(period_month) is not date or period_month.day != 1 or dimension not in (DAY, ROOM, EMPLOYEE):
        raise ValidationError("请选择有效的目标月份及业务日、直播间或人员维度。")
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if project is None:
        return None
    target = project.monthly_targets.filter(period_month=period_month, status_code=CONFIRMED).order_by("-revision_no").first()
    report = {"project_id": project.pk, "project_name": project.name, "period_month": period_month.isoformat(),
              "dimension": dimension, "target_id": target.pk if target else None,
              "target_revision_no": target.revision_no if target else None, "status_code": "TARGET_MISSING", "items": []}
    if target is None:
        return report
    lines = target.breakdowns.filter(target_scope_code=dimension, metric_code=TargetBreakdown.Metric.GSV)
    if dimension == DAY:
        lines = list(lines.filter(business_date__isnull=False).order_by("business_date", "line_no"))
    else:
        lines = list(lines.select_related("project_room__room", "member__employee", "member__project_room__room").order_by("line_no"))
    report["status_code"] = "READY" if lines else "BREAKDOWN_MISSING"
    if not lines:
        return report
    if dimension == DAY:
        report["items"] = _day_results(project, target, lines)
        return report

    frozen = _frozen_items(target, dimension)
    candidates = _scope_weight_candidates(project, period_month)["room_options" if dimension == ROOM else "member_options"]
    stable_id = (lambda line: line.project_room.room_id) if dimension == ROOM else (lambda line: line.member.employee_id)
    counts = Counter(stable_id(line) for line in lines)
    selected = []
    for line in lines:
        object_id = line.project_room_id if dimension == ROOM else line.member_id
        proofs = frozen[object_id]
        proof, issue = _scope(line, dimension, proofs, candidates, counts[stable_id(line)] > 1)
        selected.append((line, proof or (proofs[0] if len(proofs) == 1 else None), issue))

    eligible = [proof for _, proof, issue in selected if issue is None]
    last_day = period_month.replace(day=monthrange(period_month.year, period_month.month)[1])
    session_rows, unassigned, people = [], defaultdict(list), defaultdict(list)
    sources = defaultdict(list)
    if eligible:
        sessions = scoped_live_sessions(project, period_month, last_day)
        if dimension == ROOM:
            sessions = sessions.filter(project_room_id__in={proof["project_room_id"] for proof in eligible})
        session_rows = _bounded(sessions.order_by("pk"))
        unknown = [row for row in session_rows if row.business_date is None]
        for day, session_ids in unassigned_sessions_by_day(unknown, period_month, last_day).items():
            for session_id in session_ids:
                unassigned[session_id].append(day)
        if dimension == ROOM:
            sources = _room_sources([row.pk for row in session_rows if _ready_session(row)])
        else:
            confirmed = with_current_live_participants(LiveParticipant.objects.filter(pk=OuterRef("pk")))
            rows = _bounded(LiveParticipant.objects.filter(
                session_id__in=[row.pk for row in session_rows], employee_id__in={proof["employee_id"] for proof in eligible},
            ).filter(INITIAL_PENDING | Exists(confirmed)).order_by("pk"))
            for participant in rows:
                people[participant.employee_id].append(participant)
            sources = _personal_sources([row.pk for row in rows if row.status_code == CONFIRMED])

    report["items"] = [
        _result_row(line, dimension, proof, issue, session_rows, people[line.member.employee_id] if line.member_id else [], unassigned, sources)
        for line, proof, issue in selected
    ]
    return report
