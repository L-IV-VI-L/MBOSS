"""隔离工作区的项目回款反馈只读核对。"""

from django.urls import path

from apps.pm.services.collection_review import get_collection_review, get_collection_review_detail
from apps.pm.tests.business_preview_urls import PreviewRequestError, _date, _id, _private_export_status, _query, preview_endpoint


def _identifier(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise PreviewRequestError(400)
    return _id(int(value))


@preview_endpoint("GET")
def review(request):
    query = _query(request, {"project_id", "period_month", "month_basis", "kind", "link_status", "page"})
    report = get_collection_review(
        project_id=_identifier(query.get("project_id", "")), period_month=_date(query.get("period_month")),
        month_basis=query.get("month_basis", "BUSINESS"), kind=query.get("kind"), link_status=query.get("link_status"),
        page=_identifier(query.get("page", "1")),
    )
    if report is None:
        raise PreviewRequestError(404)
    return _private_export_status(report)


@preview_endpoint("GET")
def detail(request, feedback_id):
    query = _query(request, {"project_id", "history_page"})
    report = get_collection_review_detail(
        project_id=_identifier(query.get("project_id", "")), feedback_id=_id(feedback_id),
        history_page=_identifier(query.get("history_page", "1")),
    )
    if report is None:
        raise PreviewRequestError(404)
    return _private_export_status(report)


urlpatterns = [
    path("api/preview/operating/collection-review/", review),
    path("api/preview/operating/collection-review/<int:feedback_id>/", detail),
]
