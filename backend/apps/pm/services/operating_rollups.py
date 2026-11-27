"""按已确认实播业务日汇总经营区间，保存可复核的品牌月度快照。"""

from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.pm.metrics_models import SessionMetric
from apps.pm.models import ConfirmationStatus, LiveSession, MonthlyMetric
from apps.pm.services.business_days import (
    business_day_review_snapshot, latest_business_day_reviews, scoped_live_sessions, unassigned_sessions_by_day,
)
from apps.pm.services.live_fact_versions import with_current_live_sessions
from apps.pm.services.metrics import _digest, with_current_session_metric
from apps.pm.services.operating_analysis import _intervals
from apps.pm.services.operations import (
    _current_metric, _decimal, _project_lock, _required_text, monthly_refund_rate, record_monthly_metric,
)
from kit.money import sum_money


SOURCE_SYSTEM = "PM_ROLLUP"
# 品牌更正沿用原实播清单，两种来源均须跟随实际场次和无实播日失效。
LIVE_SOURCES = (SOURCE_SYSTEM, MonthlyMetric.BRAND_STATEMENT)
LEGACY_ROLLUP_METHOD = "CONFIRMED_BUSINESS_DAY_ROOM_SUM_V1"
ROLLUP_METHOD = "CONFIRMED_BUSINESS_DAY_ROOM_SUM_V2"
REFUND_RATE_METHOD = "GMV_MINUS_FINAL_GSV_OVER_GMV_V1"
CONFIRMED = ConfirmationStatus.CONFIRMED


def _month_window(project, month):
    if type(month) is not date or month.day != 1:
        raise ValidationError({"period_month": "业务月须使用该月首日。"})
    month_end = month.replace(day=monthrange(month.year, month.month)[1])
    left, right = max(month, project.starts_on), min(month_end, project.ends_on or month_end)
    return (left, right) if left <= right else None


def _seconds(sessions):
    if not sessions or any(row.duration_seconds is None for row in sessions):
        return None
    value = sum(row.duration_seconds for row in sessions)
    return value if 0 <= value < 2**31 else None


def _overlapping_rooms(sessions):
    windows = defaultdict(list)
    for row in sessions:
        windows[row.project_room.room_id].append((row.actual_start_at, row.actual_end_at))
    return sorted(room_id for room_id, times in windows.items() if _intervals(times)[1])


def _amount(values):
    if not values or any(value is None for value in values):
        return None
    with localcontext() as context:
        context.prec = 48
        value = sum_money(values)
    try:
        return format(_decimal(value, "operating_rollup", 22, 6), ".6f")
    except ValidationError:
        return None


def _session_line(session, metrics):
    """区间必须无重复地覆盖完整实播，两种金额分别核对缺值。"""
    issues = []
    end, start = session.actual_end_at, session.actual_start_at
    windows = [(item.interval_start_at, item.interval_end_at) for item in metrics]
    covered, overlap = _intervals(windows)
    if overlap:
        issues.append("INTERVAL_OVERLAP")
    if not windows or covered != end - start or any(left < start or right > end or left >= right for left, right in windows):
        issues.append("INCOMPLETE_INTERVAL_COVERAGE")
    gmv = _amount([item.gmv for item in metrics]) if not issues else None
    spend = _amount([item.ad_spend for item in metrics]) if not issues else None
    if not issues:
        if gmv is None:
            issues.append("GMV_MISSING_OR_INVALID")
        if spend is None:
            issues.append("AD_SPEND_MISSING_OR_INVALID")
    return {
        "session_id": session.pk, "project_room_id": session.project_room_id, "room_id": session.project_room.room_id,
        "room_name": session.project_room.room.name, "project_version_id": session.project_version_id,
        "actual_start_at": start.isoformat(), "actual_end_at": end.isoformat(),
        "live_duration_seconds": session.duration_seconds, "total_gmv": gmv, "total_ad_spend": spend,
        "intervals": [{
            "id": item.pk, "revision_no": item.revision_no, "interval_start_at": item.interval_start_at.isoformat(),
            "interval_end_at": item.interval_end_at.isoformat(), "end_capture_id": item.end_capture_id,
            "baseline_capture_id": item.baseline_capture_id,
        } for item in metrics],
        "issues": issues,
    }


def _day(day, sessions, metrics_by_session, review, unassigned_ids):
    confirmed = [row for row in sessions if row.status_code == CONFIRMED and row.actual_end_at is not None]
    pending_ids = [row.pk for row in sessions if row.status_code != CONFIRMED or row.actual_end_at is None]
    overlapping_room_ids = _overlapping_rooms(confirmed)
    lines = [_session_line(row, metrics_by_session[row.pk]) for row in confirmed]
    issues = {code for line in lines for code in line["issues"]}
    if pending_ids or unassigned_ids:
        issues.add("PENDING_SESSIONS")
    if overlapping_room_ids:
        issues.add("ROOM_OVERLAP")
    if not confirmed and (sessions or unassigned_ids):
        issues.add("NO_CONFIRMED_SESSIONS")
    complete_sessions = bool(confirmed) and not pending_ids and not overlapping_room_ids and not unassigned_ids
    duration = _seconds(confirmed) if complete_sessions else None
    gmv = _amount([line["total_gmv"] for line in lines]) if complete_sessions else None
    spend = _amount([line["total_ad_spend"] for line in lines]) if complete_sessions else None
    if complete_sessions and any(value is None for value in (duration, gmv, spend)) and not issues:
        issues.add("ROLLUP_LIMIT")
    blockers = sorted([row.pk for row in sessions] + unassigned_ids)
    no_live = business_day_review_snapshot(review, blockers) if review else None
    if no_live and no_live["status_code"] == "CONFIRMED":
        duration, gmv, spend = 0, "0.000000", "0.000000"
    return {
        "business_date": day.isoformat(), "live_duration_seconds": duration, "total_gmv": gmv, "total_ad_spend": spend,
        "confirmed_session_count": len(confirmed), "pending_session_ids": pending_ids,
        "overlapping_room_ids": overlapping_room_ids, "sessions": lines, "issues": sorted(issues),
        "no_live_review": no_live, "blocking_session_ids": blockers,
    }


def _build_rollup(project, month):
    window = _month_window(project, month)
    if window is None:
        return {"window": None, "days": [], "issues": ["NO_PROJECT_WINDOW"], "is_ready": False,
                "live_duration_seconds": None, "total_gmv": None, "total_ad_spend": None,
                "unassigned_business_day_session_ids": [], "days_without_records": 0, "confirmed_no_live_days": 0}
    left, right = window
    sessions = list(scoped_live_sessions(project, left, right).select_related("project_room__room")
                    .order_by("business_date", "actual_start_at", "id"))
    confirmed_ids = {row.pk for row in sessions if row.business_date and row.status_code == CONFIRMED}
    current = with_current_session_metric(SessionMetric.objects.filter(session_id__in=confirmed_ids))
    metrics = defaultdict(list)
    for item in current.order_by("session_id", "interval_start_at", "id"):
        metrics[item.session_id].append(item)
    by_day, unassigned = defaultdict(list), []
    for session in sessions:
        if session.business_date is None:
            unassigned.append(session)
        else:
            by_day[session.business_date].append(session)
    unassigned_by_day = unassigned_sessions_by_day(unassigned, left, right)
    reviews = {row.business_date: row for row in latest_business_day_reviews(project, left, right)}
    days = [_day(day, by_day.get(day, []), metrics, reviews.get(day), unassigned_by_day.get(day, []))
            for day in sorted(by_day.keys() | reviews.keys() | unassigned_by_day.keys())]
    no_live_days = [day for day in days if day["no_live_review"] and day["no_live_review"]["status_code"] == "CONFIRMED"]
    uncovered = (right - left).days + 1 - len(by_day) - len(no_live_days)
    issues = set(code for day in days for code in day["issues"])
    if unassigned:
        issues.add("UNASSIGNED_BUSINESS_DAY")
    confirmed = [row for row in sessions if row.pk in confirmed_ids and row.actual_end_at is not None]
    all_days_explicitly_empty = not uncovered and bool(no_live_days) and not by_day and not unassigned
    if not confirmed and not all_days_explicitly_empty:
        issues.add("NO_CONFIRMED_SESSIONS")
    if _overlapping_rooms(confirmed):
        issues.add("ROOM_OVERLAP")
    complete_sessions = bool(confirmed) and not ({"UNASSIGNED_BUSINESS_DAY", "PENDING_SESSIONS", "ROOM_OVERLAP"} & issues)
    # 撤销或失效后未登记场次的日期继续保持未核状态，不参与求和。
    adopted_days = [day for day in days if day["confirmed_session_count"]] + no_live_days
    amounts_ready = complete_sessions or all_days_explicitly_empty
    gmv = _amount([day["total_gmv"] for day in adopted_days]) if amounts_ready else None
    spend = _amount([day["total_ad_spend"] for day in adopted_days]) if amounts_ready else None
    duration = 0 if all_days_explicitly_empty else _seconds(confirmed) if complete_sessions else None
    if complete_sessions and any(value is None for value in (gmv, spend, duration)) and not issues:
        issues.add("ROLLUP_LIMIT")
    return {
        "window": {"starts_on": left.isoformat(), "ends_on": right.isoformat()},
        "days_without_records": uncovered, "days": days, "confirmed_no_live_days": len(no_live_days),
        "unassigned_business_day_session_ids": [row.pk for row in unassigned], "is_ready": not issues,
        "live_duration_seconds": duration, "total_gmv": gmv, "total_ad_spend": spend, "issues": sorted(issues),
    }


def _gsv_options(rows):
    options = rows.filter(status_code=CONFIRMED, final_gsv__isnull=False, gsv_confirmation_note__isnull=False).exclude(
        gsv_confirmation_note="",
    ).order_by("-revision_no")
    brand = options.filter(source_system_code=MonthlyMetric.BRAND_STATEMENT).first()
    if brand:
        # 经营来源可以重算。当月已有更正单时，历史账单只供回查。
        return options.filter(pk=brand.pk)
    return options


def _adopted_session_ids(row):
    return {session["session_id"] for day in row.input_manifest.get("rollup", {}).get("days", [])
            for session in day.get("sessions", [])}


def stale_rollup_session_ids(rows):
    """定位月报实际采用的失效场次版本，保留历史清单及独立确认的 GSV。"""
    adopted_by_monthly_metric = {row.pk: _adopted_session_ids(row) for row in rows if row.source_system_code in LIVE_SOURCES}
    adopted_ids = set().union(*adopted_by_monthly_metric.values())
    current_ids = set(with_current_live_sessions(LiveSession.objects.filter(pk__in=adopted_ids)).values_list("pk", flat=True))
    return {metric_id: sorted(adopted - current_ids) for metric_id, adopted in adopted_by_monthly_metric.items()}


def invalidate_rollups_for_live_session(session):
    """在更正确认的项目锁内，标记实际采用原场次版本的汇总。"""
    if session.business_date is None:
        return
    rows = MonthlyMetric.objects.filter(
        project_id=session.project_room.project_id, period_month=session.business_date.replace(day=1),
        source_system_code__in=LIVE_SOURCES, live_fact_invalidated_at__isnull=True,
    )
    affected = [row.pk for row in rows.only("pk", "input_manifest").iterator(chunk_size=200)
                if session.pk in _adopted_session_ids(row)]
    if affected:
        rows.filter(pk__in=affected).update(live_fact_invalidated_at=timezone.now())


def _gsv_reference(row):
    return {
        "id": row.pk, "revision_no": row.revision_no, "final_gsv": format(row.final_gsv, ".6f"),
        "gsv_confirmation_note": row.gsv_confirmation_note,
        "source_record_key": row.source_record_key, "source_version_key": row.source_version_key,
    }


def _selected_gsv(rows, current, selected_id):
    options = _gsv_options(rows)
    if selected_id is not None:
        chosen = options.filter(pk=selected_id).first()
    elif current is not None and current.final_gsv is not None:
        chosen = options.filter(pk=current.pk).first() or options.filter(source_system_code=MonthlyMetric.BRAND_STATEMENT).first()
    elif options.exists():
        raise ValidationError({"gsv_source_id": "本月有已确认的 GSV 依据，请明确选择。"})
    else:
        return None
    if chosen is None or not chosen.gsv_confirmation_note.strip():
        raise ValidationError({"gsv_source_id": "请选择本项目本月有核对说明的已确认 GSV 版本。"})
    return _gsv_reference(chosen)


def _rollup_token(rollup, current, method=ROLLUP_METHOD):
    return _digest([method, rollup, current.pk if current else None])


def _verification_rollup(rollup, method):
    # 旧草稿仍可按原口径确认，新增或改版的业务日依据须刷新后重存。
    if method == ROLLUP_METHOD:
        return rollup
    if method == LEGACY_ROLLUP_METHOD and not any(day["no_live_review"] for day in rollup["days"]):
        original = {key: value for key, value in rollup.items() if key != "confirmed_no_live_days"}
        original["days"] = [{key: value for key, value in day.items() if key not in {"no_live_review", "blocking_session_ids"}}
                            for day in rollup["days"]]
        return original
    return None


@transaction.atomic
def get_monthly_operating_rollup(*, project_id, period_month):
    """返回品牌经营的日明细、月建议及可采用 GSV，查询过程不写库。"""
    project = _project_lock(project_id)
    rollup = _build_rollup(project, period_month)
    rows = project.monthly_metrics.filter(period_month=period_month)
    current = _current_metric(rows)
    options = [_gsv_reference(row) for row in _gsv_options(rows) if row.gsv_confirmation_note.strip()]
    stale_session_ids = stale_rollup_session_ids([current]).get(current.pk, []) if current else []
    return {
        **rollup, "rollup_token": _rollup_token(rollup, current), "gsv_options": options,
        "current_monthly_metric_id": current.pk if current else None,
        "current_rollup_requires_live_review": bool(current and (current.live_fact_invalidated_at or stale_session_ids)),
        "stale_live_session_ids": stale_session_ids,
        "current_gsv_requires_review": bool(current and current.final_gsv is not None
                                           and not (current.gsv_confirmation_note or "").strip()),
    }


@transaction.atomic
def record_operating_rollup(*, project_id, project_version_id, period_month, rollup_token,
                            source_record_key, review_reference, gsv_source_id=None, actor_id=None):
    """保存完整汇总的草稿，固定当前确认基准、区间来源和采用的 GSV。"""
    project = _project_lock(project_id)
    rows = project.monthly_metrics.filter(period_month=period_month)
    key = _required_text(source_record_key, "source_record_key", 128)
    reference = _required_text(review_reference, "review_reference", 255)
    arguments = {"project_version_id": project_version_id, "rollup_token": rollup_token,
                 "gsv_source_id": gsv_source_id, "review_reference": reference}
    existing = rows.filter(source_system_code=SOURCE_SYSTEM, source_record_key=key, source_version_key="1", source_line_key="ROOT").first()
    if existing is not None:
        if existing.input_manifest.get("request") != arguments:
            raise ValidationError({"source_record_key": "同一汇总请求已登记，内容发生变化。"})
        return existing
    current = _current_metric(rows)
    rollup = _build_rollup(project, period_month)
    if not rollup["is_ready"] or rollup_token != _rollup_token(rollup, current):
        raise ValidationError({"rollup_token": "经营来源仍待核或已变化，请重新查询汇总。"})
    gsv = _selected_gsv(rows, current, gsv_source_id)
    manifest = {
        "origin": SOURCE_SYSTEM, "method": ROLLUP_METHOD, "request": arguments, "rollup": rollup,
        "current_monthly_metric_id": current.pk if current else None, "gsv_basis": gsv,
        "refund_rate_method": REFUND_RATE_METHOD,
    }
    return record_monthly_metric(
        project_id=project_id, project_version_id=project_version_id, period_month=period_month,
        source_system_code=SOURCE_SYSTEM, source_record_key=key, source_version_key="1", source_line_key="ROOT",
        live_duration_seconds=rollup["live_duration_seconds"], total_gmv=rollup["total_gmv"],
        total_ad_spend=rollup["total_ad_spend"], input_manifest=manifest, source_reference=reference,
        final_gsv=gsv["final_gsv"] if gsv else None, gsv_confirmation_note=gsv["gsv_confirmation_note"] if gsv else None,
        actor_id=actor_id,
    )


def verify_monthly_operating_rollup(project, metric, current):
    """在确认项目锁内验证草稿的来源、采用数值及版本仍然一致。"""
    if metric.no_live_invalidated_at is not None:
        raise ValidationError({"metric_id": "采用的无实播结论已经失效，请重新查询并登记汇总。"})
    if metric.live_fact_invalidated_at is not None or stale_rollup_session_ids([metric]).get(metric.pk):
        raise ValidationError({"metric_id": "采用的实播场次已有确认更正，请重新查询并登记汇总。"})
    manifest = metric.input_manifest
    arguments = manifest.get("request")
    if manifest.get("origin") != SOURCE_SYSTEM or not isinstance(arguments, dict):
        raise ValidationError({"metric_id": "该汇总草稿缺少完整的来源记录。"})
    rows = project.monthly_metrics.filter(period_month=metric.period_month)
    rollup = _build_rollup(project, metric.period_month)
    method = manifest.get("method")
    verification_rollup = _verification_rollup(rollup, method)
    gsv = _selected_gsv(rows, current, arguments.get("gsv_source_id"))
    monthly_fields = (
        metric.live_duration_seconds, _amount([metric.total_gmv]), _amount([metric.total_ad_spend]),
        _amount([metric.final_gsv]), metric.gsv_confirmation_note,
    )
    expected = (rollup["live_duration_seconds"], rollup["total_gmv"], rollup["total_ad_spend"],
                gsv["final_gsv"] if gsv else None, gsv["gsv_confirmation_note"] if gsv else None)
    # 新汇总按清单中的公式复核，包括原比例被清空的情况。旧草稿仍可按其原始清单确认。
    rate_method = manifest.get("refund_rate_method")
    verify_rate = "refund_rate_method" in manifest or metric.implied_refund_rate is not None
    expected_rate = monthly_refund_rate(metric.total_gmv, metric.final_gsv, metric.gsv_confirmation_note)
    if (
        verification_rollup is None or not rollup["is_ready"]
        or ("refund_rate_method" in manifest and rate_method != REFUND_RATE_METHOD)
        or (verify_rate and metric.implied_refund_rate != expected_rate)
        or manifest.get("rollup") != verification_rollup or manifest.get("gsv_basis") != gsv
        or arguments.get("rollup_token") != _rollup_token(verification_rollup, current, method)
        or arguments.get("project_version_id") != metric.project_version_id
        or arguments.get("review_reference") != metric.source_reference
        or monthly_fields != expected
    ):
        raise ValidationError({"metric_id": "经营来源或 GSV 版本已变化，请重新查询并登记汇总。"})
