"""供项目与 HR 隔离预览共用的工作簿结构检查入口。"""

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.urls import path

from apps.pm.tests.business_preview_urls import _body, _query, preview_endpoint
from kit.workbook_import import WORKBOOK_JSON_BYTES, inspect_workbook_columns, inspect_workbook_sheets


@preview_endpoint("POST")
def inspect_workbook(request, *, use_header=False):
    _query(request, set())
    required = {"data", "sheet", "header_row"} if use_header else {"data"}
    payload = _body(request, required, max_bytes=WORKBOOK_JSON_BYTES)
    key = "columns" if use_header else "sheets"
    try:
        items = inspect_workbook_columns(**payload) if use_header else inspect_workbook_sheets(**payload)
        report = {key: items, "file_error": None}
    except ValidationError as error:
        report = {key: [], "file_error": " ".join(error.messages)}
    return JsonResponse(report, headers={"Cache-Control": "no-store"})


urlpatterns = [
    path("api/preview/workbook-import/sheets/", inspect_workbook),
    path("api/preview/workbook-import/columns/", inspect_workbook, {"use_header": True}),
]
