"""隔离预览中的实播更正前引用核对。"""

from django.urls import path

from apps.pm.services.live_reference_review import LiveReferenceNotFound, review_live_references
from apps.pm.tests.business_preview_urls import (
    PreviewRequestError, _id, _private_export_status, _query, preview_endpoint,
)


@preview_endpoint("GET")
def live_reference_review(request):
    query = _query(request, {"project_id", "session_id", "participant_id"})
    try:
        project_id = _id(int(query.get("project_id", "")))
        session_id = _id(int(query.get("session_id", "")))
        participant_id = _id(int(query["participant_id"])) if "participant_id" in query else None
    except ValueError:
        raise PreviewRequestError(400) from None
    try:
        review = review_live_references(project_id=project_id, session_id=session_id, participant_id=participant_id)
    except LiveReferenceNotFound:
        raise PreviewRequestError(404) from None
    return _private_export_status(review)


urlpatterns = [
    path("api/preview/operating/live-reference-review/", live_reference_review),
]
