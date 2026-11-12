"""固定首次入职花名册的回环隔离预览入口。"""

from django.http import HttpResponse
from django.urls import path

from apps.hr.services.roster_import import (
    ROSTER_IMPORT_FILENAME, build_roster_import_template, commit_roster_import, preflight_roster_import,
)
from apps.pm.tests.business_preview_urls import _body, _private_export_status, _query, _text, preview_endpoint
from kit.workbook_import import WORKBOOK_JSON_BYTES


@preview_endpoint("GET")
def template(request):
    _query(request, set())
    response = HttpResponse(
        build_roster_import_template(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{ROSTER_IMPORT_FILENAME}"'
    response["Cache-Control"] = "private, no-store"
    return response


def _import_request(request, *, commit=False):
    _query(request, set())
    required = {"source_record_key", "workbook_data"}
    if commit:
        required.add("preview_token")
    payload = _body(request, required, max_bytes=WORKBOOK_JSON_BYTES)
    params = {"source_record_key": _text(payload["source_record_key"], 128), "workbook_data": payload["workbook_data"]}
    if commit:
        report = commit_roster_import(**params, preview_token=_text(payload["preview_token"], 64))
    else:
        report = preflight_roster_import(**params)
    return _private_export_status(report)


@preview_endpoint("POST")
def preflight(request):
    return _import_request(request)


@preview_endpoint("POST")
def commit(request):
    return _import_request(request, commit=True)


urlpatterns = [
    path("api/preview/roster/import/template/", template),
    path("api/preview/roster/import/preflight/", preflight),
    path("api/preview/roster/import/commit/", commit),
]
