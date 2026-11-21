"""隔离预览的标准 CSV 模板、原始列映射、预检及提交入口。"""

from django.http import JsonResponse
from django.urls import path

from apps.pm.services.metric_capture_import import (
    capture_import_columns, capture_import_template, commit_capture_import, preflight_capture_import,
)
from apps.pm.tests.business_preview_urls import PreviewRequestError, _body, _id, _query, preview_endpoint
from kit.workbook_import import WORKBOOK_JSON_BYTES


@preview_endpoint("GET")
def template(request):
    query = _query(request, {"scope_code"})
    return JsonResponse(capture_import_template(scope_code=query.get("scope_code")))


@preview_endpoint("POST")
def columns(request):
    _query(request, set())
    payload = _body(request, {"csv"})
    return JsonResponse(capture_import_columns(payload["csv"]))


def _mapping(payload):
    if "column_mapping" in payload and not isinstance(payload["column_mapping"], dict):
        raise PreviewRequestError(400)
    return payload.get("column_mapping")


@preview_endpoint("POST")
def preflight(request):
    _query(request, set())
    payload = _body(request, {"project_id", "csv"}, {"column_mapping", "scope_code"})
    return JsonResponse(preflight_capture_import(project_id=_id(payload["project_id"]), content=payload["csv"],
                                                column_mapping=_mapping(payload), scope_code=payload.get("scope_code")))


@preview_endpoint("POST")
def commit(request):
    _query(request, set())
    payload = _body(request, {"project_id", "csv"}, {"column_mapping", "preview_token", "scope_code"})
    if "preview_token" in payload and "column_mapping" not in payload:
        raise PreviewRequestError(400)
    return JsonResponse(commit_capture_import(project_id=_id(payload["project_id"]), content=payload["csv"],
                                             column_mapping=_mapping(payload), preview_token=payload.get("preview_token"),
                                             scope_code=payload.get("scope_code")))


@preview_endpoint("POST")
def workbook_import(request, *, submit=False):
    """工作簿端点单独限制读取大小，标准 CSV 请求体上限沿用原值。"""
    _query(request, set())
    required = {"project_id", "workbook", "column_mapping"}
    if submit:
        required.add("preview_token")
    payload = _body(request, required, {"scope_code"}, max_bytes=WORKBOOK_JSON_BYTES)
    if not isinstance(payload["workbook"], dict):
        raise PreviewRequestError(400)
    inputs = {"project_id": _id(payload["project_id"]), "workbook": payload["workbook"], "column_mapping": _mapping(payload),
              "scope_code": payload.get("scope_code")}
    report = commit_capture_import(**inputs, preview_token=payload["preview_token"]) if submit else preflight_capture_import(**inputs)
    return JsonResponse(report, headers={"Cache-Control": "no-store"})


urlpatterns = [
    path("api/preview/metric-capture-import/template/", template),
    path("api/preview/metric-capture-import/columns/", columns),
    path("api/preview/metric-capture-import/preflight/", preflight),
    path("api/preview/metric-capture-import/commit/", commit),
    path("api/preview/metric-capture-import/workbook/preflight/", workbook_import),
    path("api/preview/metric-capture-import/workbook/commit/", workbook_import, {"submit": True}),
]
