"""隔离预览中按品牌、人员及业务日查实际业绩来源。"""

from django.urls import path

from apps.hr.services.achievement_sources import get_achievement_source_detail, list_achievement_options, list_achievement_sources
from apps.pm.tests.business_preview_urls import PreviewRequestError, _date, _id, _private_export_status, _query, _text, preview_endpoint


def _integer(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise PreviewRequestError(400)
    return _id(int(value))


@preview_endpoint("GET")
def achievement_sources(request):
    lookup_ids = {"project_id", "department_id", "position_id", "employee_id"}
    query = _query(request, {"start_on", "end_on", "employment_type_code", "role_code", "page"} | lookup_ids)
    return _private_export_status(list_achievement_sources(
        start_on=_date(query.get("start_on")), end_on=_date(query.get("end_on")),
        **{key: _integer(query[key]) for key in lookup_ids if key in query},
        employment_type_code=_text(query["employment_type_code"], 32) if "employment_type_code" in query else None,
        role_code=_text(query["role_code"], 32) if "role_code" in query else None,
        page=_integer(query.get("page", "1")),
    ))


@preview_endpoint("GET")
def achievement_options(request):
    query = _query(request, {"kind", "q"})
    return _private_export_status(list_achievement_options(
        kind=_text(query.get("kind"), 10), query=_text(query.get("q", ""), 128, blank=True).strip(),
    ))


@preview_endpoint("GET")
def achievement_detail(request, participant_id):
    query = _query(request, {"page"})
    result = get_achievement_source_detail(participant_id=_id(participant_id), page=_integer(query.get("page", "1")))
    if result is None:
        raise PreviewRequestError(404)
    return _private_export_status(result)


urlpatterns = [
    path("api/preview/hr-achievement/", achievement_sources),
    path("api/preview/hr-achievement/options/", achievement_options),
    path("api/preview/hr-achievement/<int:participant_id>/", achievement_detail),
]
