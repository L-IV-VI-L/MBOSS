"""隔离预览的月度经营登记、确认及只读历史。"""

from calendar import monthrange
from datetime import datetime, time

from django.db.models import Q
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.pm.models import ConfirmationStatus, MonthlyMetric, ProjectVersion
from apps.pm.services.business_days import (
    LiveActivityConflict, get_business_day_reviews, record_business_day_review, stale_no_live_dates,
)
from apps.pm.services.operating_rollups import SOURCE_SYSTEM, get_monthly_operating_rollup, record_operating_rollup, stale_rollup_session_ids
from apps.pm.services.operations import _decimal, confirm_monthly_metric, record_monthly_metric
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint,
)


def _month(value):
    month = _date(value)
    if month.day != 1:
        raise PreviewRequestError(400)
    return month


def _record(row, current_id=None, stale_dates=(), stale_sessions=()):
    no_live_review = row.no_live_invalidated_at is not None or bool(stale_dates)
    live_review = row.live_fact_invalidated_at is not None or bool(stale_sessions)
    requires_review = no_live_review or live_review
    return {
        "id": row.pk,
        "revision_no": row.revision_no,
        "project_version_id": row.project_version_id,
        "project_revision_no": row.project_version.revision_no,
        "period_month": row.period_month,
        "status_code": row.status_code,
        "is_current": row.pk == current_id,
        "is_rollup": row.source_system_code == SOURCE_SYSTEM,
        "live_duration_seconds": None if requires_review else row.live_duration_seconds,
        "total_gmv": None if requires_review else _decimal_text(row.total_gmv),
        "total_ad_spend": None if requires_review else _decimal_text(row.total_ad_spend),
        "final_gsv": _decimal_text(row.final_gsv),
        "source_record_key": row.source_record_key,
        "source_version_key": row.source_version_key,
        "source_reference": row.source_reference,
        "gsv_confirmation_note": row.gsv_confirmation_note,
        "confirmed_at": timezone.localtime(row.confirmed_at).isoformat() if row.confirmed_at else None,
        "requires_no_live_review": no_live_review, "stale_no_live_dates": list(stale_dates),
        "requires_live_review": live_review, "stale_live_session_ids": list(stale_sessions),
    }


def _current_id(rows):
    return rows.filter(status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").values_list("id", flat=True).first()


@preview_endpoint("GET", "POST")
def monthly_metrics(request):
    if request.method == "GET":
        query = _query(request, {"project_id", "period_month"})
        try:
            project_id = _id(int(query["project_id"]))
            month = _month(query["period_month"])
        except (KeyError, ValueError):
            raise PreviewRequestError(400) from None
        zone = timezone.get_default_timezone()
        month_start = datetime.combine(month, time.min, tzinfo=zone)
        month_end = datetime.combine(month.replace(day=monthrange(month.year, month.month)[1]), time.max, tzinfo=zone)
        versions = ProjectVersion.objects.filter(project_id=project_id, effective_from_at__lte=month_end).filter(
            Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=month_start),
        ).order_by("-revision_no")
        rows = MonthlyMetric.objects.filter(project_id=project_id, period_month=month).select_related("project_version").order_by("-revision_no")
        current_id = _current_id(rows)
        displayed = list(rows[:MAX_ROWS])
        stale = stale_no_live_dates([row for row in displayed if row.source_system_code == SOURCE_SYSTEM])
        revised_live = stale_rollup_session_ids(displayed)
        return JsonResponse({
            "project_versions": [{"id": row.pk, "revision_no": row.revision_no,
                                  "effective_from_on": timezone.localtime(row.effective_from_at, zone).date(),
                                  "department_name": row.department_name_snapshot} for row in versions[:MAX_ROWS]],
            "items": [_record(row, current_id, stale.get(row.pk, ()), revised_live.get(row.pk, ())) for row in displayed],
        })

    _query(request, set())
    payload = _body(request, {"project_id", "project_version_id", "period_month", "live_duration_seconds",
                              "source_record_key", "source_version_key"},
                    {"source_reference", "total_gmv", "total_ad_spend", "final_gsv", "gsv_confirmation_note"})
    duration = payload["live_duration_seconds"]
    if type(duration) is not int or not 0 <= duration < 2**31:
        raise PreviewRequestError(400)
    note = _text(payload["gsv_confirmation_note"], 4000).strip() if "gsv_confirmation_note" in payload else None
    reference = _text(payload["source_reference"], 255).strip() if "source_reference" in payload else None
    values = {
        key: _decimal(_text(payload[key], 48), key, 22, 6) if key in payload else None
        for key in ("total_gmv", "total_ad_spend", "final_gsv")
    }
    if values["final_gsv"] is not None and not note:
        raise PreviewRequestError(400)
    row = record_monthly_metric(
        project_id=_id(payload["project_id"]), project_version_id=_id(payload["project_version_id"]),
        period_month=_month(payload["period_month"]), live_duration_seconds=duration,
        source_system_code="MANUAL", source_line_key="ROOT",
        source_record_key=_text(payload["source_record_key"], 128), source_version_key=_text(payload["source_version_key"], 64),
        source_reference=reference, gsv_confirmation_note=note,
        input_manifest={"origin": "MANUAL", "live_duration_seconds": duration,
                        "values": {key: format(value, ".6f") if value is not None else None for key, value in values.items()},
                        "source_reference": reference, "gsv_confirmation_note": note},
        **values,
    )
    revisions = MonthlyMetric.objects.filter(project_id=row.project_id, period_month=row.period_month)
    return JsonResponse(_record(row, _current_id(revisions)), status=201)


@preview_endpoint("POST")
def confirm(request, metric_id):
    _query(request, set())
    _body(request, set())
    row = confirm_monthly_metric(_id(metric_id))
    revisions = MonthlyMetric.objects.filter(project_id=row.project_id, period_month=row.period_month)
    stale = stale_no_live_dates([row]).get(row.pk, ()) if row.source_system_code == SOURCE_SYSTEM else ()
    revised_live = stale_rollup_session_ids([row]).get(row.pk, ())
    return JsonResponse(_record(row, _current_id(revisions), stale, revised_live))


@preview_endpoint("GET", "POST")
def operating_rollup(request):
    """读取按实播业务日的经营汇总，或保存完整范围的可复核草稿。"""
    if request.method == "GET":
        query = _query(request, {"project_id", "period_month"})
        try:
            project_id, month = _id(int(query["project_id"])), _month(query["period_month"])
        except (KeyError, ValueError):
            raise PreviewRequestError(400) from None
        return JsonResponse(get_monthly_operating_rollup(project_id=project_id, period_month=month))
    _query(request, set())
    payload = _body(request, {"project_id", "project_version_id", "period_month", "rollup_token", "source_record_key", "review_reference"},
                    {"gsv_source_id"})
    row = record_operating_rollup(
        project_id=_id(payload["project_id"]), project_version_id=_id(payload["project_version_id"]),
        period_month=_month(payload["period_month"]), rollup_token=_text(payload["rollup_token"], 64),
        source_record_key=_text(payload["source_record_key"], 128), review_reference=_text(payload["review_reference"], 255),
        gsv_source_id=_id(payload["gsv_source_id"]) if "gsv_source_id" in payload else None,
    )
    revisions = MonthlyMetric.objects.filter(project_id=row.project_id, period_month=row.period_month)
    return JsonResponse(_record(row, _current_id(revisions), stale_no_live_dates([row]).get(row.pk, ())), status=201)


@preview_endpoint("GET", "POST")
def business_day_reviews(request):
    """隔离预览中的无实播业务日确认、撤销及修订历史。"""
    if request.method == "GET":
        query = _query(request, {"project_id", "business_date"})
        try:
            project_id = _id(int(query["project_id"]))
            business_date = _date(query["business_date"])
        except (KeyError, ValueError):
            raise PreviewRequestError(400) from None
        return JsonResponse({"items": get_business_day_reviews(project_id=project_id, business_date=business_date)})
    _query(request, set())
    payload = _body(request, {"project_id", "business_date", "decision_code", "basis", "request_key"}, {"supersedes_id"})
    try:
        row = record_business_day_review(
            project_id=_id(payload["project_id"]), business_date=_date(payload["business_date"]),
            decision_code=_text(payload["decision_code"], 16), basis=_text(payload["basis"], 4000),
            request_key=_text(payload["request_key"], 64),
            supersedes_id=_id(payload["supersedes_id"]) if "supersedes_id" in payload else None,
        )
    except LiveActivityConflict:
        raise PreviewRequestError(409) from None
    return JsonResponse(row, status=201)


@preview_endpoint("GET")
def rollup_evidence(request, metric_id):
    """只读返回该版本冻结的月度汇总及来源。"""
    query = _query(request, {"project_id"})
    try:
        project_id = _id(int(query["project_id"]))
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None
    row = MonthlyMetric.objects.filter(project_id=project_id, pk=_id(metric_id), source_system_code=SOURCE_SYSTEM).first()
    if row is None:
        raise PreviewRequestError(404)
    return JsonResponse(row.input_manifest)


urlpatterns = [
    path("api/preview/monthly-metrics/", monthly_metrics),
    path("api/preview/monthly-metrics/rollup/", operating_rollup),
    path("api/preview/monthly-metrics/business-day-reviews/", business_day_reviews),
    path("api/preview/monthly-metrics/<int:metric_id>/confirm/", confirm),
    path("api/preview/monthly-metrics/<int:metric_id>/rollup-evidence/", rollup_evidence),
]
