"""隔离工作区按月展示已经确认的经营、目标和利润版本。"""

from django.http import JsonResponse
from django.urls import path

from apps.pm.services.allocation_balances import get_allocation_balances
from apps.pm.services.operating_analysis import get_operating_analysis
from apps.pm.services.project_overview import (
    MAX_AGENCY_PROJECTS, compare_project_month_gsv, get_agency_month_overview, get_month_result_series,
    get_project_gmv_trend, get_project_month_overview,
)
from apps.pm.services.target_gsv_comparison import get_target_gsv_comparison
from apps.pm.tests.business_preview_urls import MAX_ROWS, PreviewRequestError, _date, _decimal_text, _id, _query, _text, preview_endpoint


def _optional_scope_id(query, field):
    if field not in query:
        return None
    raw = query[field]
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
        raise PreviewRequestError(400)
    return _id(int(raw))


@preview_endpoint("GET")
def overview(request):
    query = _query(request, {"period_month", "department_id", "project_id"})
    report = get_project_month_overview(
        period_month=_date(query.get("period_month")), department_id=_optional_scope_id(query, "department_id"),
        project_id=_optional_scope_id(query, "project_id"), row_limit=MAX_ROWS,
    )
    return JsonResponse(report)


@preview_endpoint("GET")
def agency_overview(request):
    query = _query(request, {"period_month", "project_ids", "page"})
    raw = query.get("project_ids", "").split(",", MAX_AGENCY_PROJECTS)
    if len(raw) > MAX_AGENCY_PROJECTS or any(not part.isascii() or not part.isdecimal() or len(part) > 19 for part in raw):
        raise PreviewRequestError(400)
    page = _optional_scope_id(query, "page")
    return JsonResponse(get_agency_month_overview(
        period_month=_date(query.get("period_month")), project_ids=[_id(int(part)) for part in raw],
        page=1 if page is None else page, page_size=MAX_ROWS,
    ))


@preview_endpoint("GET")
def gmv_trend(request):
    query = _query(request, {"project_id", "start_month", "end_month"})
    project_id = _optional_scope_id(query, "project_id")
    if project_id is None:
        raise PreviewRequestError(400)
    report = get_project_gmv_trend(
        project_id=project_id, start_month=_date(query.get("start_month")), end_month=_date(query.get("end_month")),
    )
    if report is None:
        raise PreviewRequestError(404)
    return JsonResponse(report)


@preview_endpoint("GET")
def month_result_series(request):
    query = _query(request, {"start_month", "end_month", "project_id", "department_id", "project_status_code", "grade_code"})
    return JsonResponse(get_month_result_series(
        start_month=_date(query.get("start_month")), end_month=_date(query.get("end_month")), row_limit=MAX_ROWS,
        project_id=_optional_scope_id(query, "project_id"), department_id=_optional_scope_id(query, "department_id"),
        project_status_code=query.get("project_status_code"), grade_code=_text(query["grade_code"], 32) if "grade_code" in query else None,
    ))


@preview_endpoint("GET")
def project_comparison(request):
    query = _query(request, {"period_month", "project_ids"})
    month = _date(query.get("period_month"))
    raw = query.get("project_ids", "").split(",", MAX_ROWS)
    if len(raw) > MAX_ROWS or any(not part.isascii() or not part.isdecimal() or len(part) > 19 for part in raw):
        raise PreviewRequestError(400)
    items = compare_project_month_gsv(project_ids=[_id(int(part)) for part in raw], period_month=month)
    for row in items:
        for key in ("gsv", "gsv_target", "gsv_progress"):
            row[key] = _decimal_text(row[key])
    return JsonResponse({"items": items, "period_month": month})


@preview_endpoint("GET")
def allocation_balances(request):
    """按明确范围核对人工及共享费用的已记录分摊余额。"""
    query = _query(request, {"period_month", "department_id"})
    return JsonResponse(get_allocation_balances(
        period_month=_date(query.get("period_month")), department_id=_optional_scope_id(query, "department_id"),
        row_limit=MAX_ROWS,
    ))


@preview_endpoint("GET")
def target_gsv_comparison(request):
    """读取业务日、房间或人员维度的确认实播 GSV 对照。"""
    query = _query(request, {"project_id", "period_month", "dimension"})
    try:
        project_id = _id(int(query["project_id"]))
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None
    report = get_target_gsv_comparison(project_id=project_id, period_month=_date(query.get("period_month")),
                                       dimension=query.get("dimension"))
    if report is None:
        raise PreviewRequestError(404)
    for row in report["items"]:
        for key in ("target_gsv", "confirmed_gsv_subtotal", "actual_gsv", "completion_percent"):
            row[key] = _decimal_text(row[key])
    return JsonResponse(report)


@preview_endpoint("GET")
def operating_analysis(request):
    query = _query(request, {"project_id", "start_on", "end_on", "dimension", "metric", "order", "subject_id"})
    try:
        project_id = _id(int(query.get("project_id", "")))
        subject_id = _id(int(query["subject_id"])) if "subject_id" in query else None
    except ValueError:
        raise PreviewRequestError(400) from None
    report = get_operating_analysis(
        project_id=project_id, start_on=_date(query.get("start_on")), end_on=_date(query.get("end_on")),
        dimension=query.get("dimension"), metric_code=query.get("metric"), order_code=query.get("order", "NAME"),
        subject_id=subject_id,
    )
    if report is None:
        raise PreviewRequestError(404)
    return JsonResponse(report)


urlpatterns = [
    path("api/preview/project-overview/", overview),
    path("api/preview/project-overview/agency/", agency_overview),
    path("api/preview/project-overview/gmv-trend/", gmv_trend),
    path("api/preview/project-overview/month-result-series/", month_result_series),
    path("api/preview/project-overview/allocation-balances/", allocation_balances),
    path("api/preview/project-overview/comparison/", project_comparison),
    path("api/preview/project-overview/target-gsv-comparison/", target_gsv_comparison),
    path("api/preview/project-overview/operating-analysis/", operating_analysis),
]
