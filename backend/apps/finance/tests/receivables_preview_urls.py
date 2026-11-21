"""应收的隔离联验入口，沿用现有预览环境及请求校验。"""

from django.urls import path
from django.utils import timezone

from apps.finance.services.receivables import (
    allocate_receivable, complete_receivable, confirm_receivable, get_receivable, import_opening_receivables,
    list_receivables, movement_payload, receivable_payload, record_receivable, reverse_receivable,
)
from apps.pm.tests.business_preview_urls import (
    PreviewRequestError, _body, _date, _id, _private_export_status, _query, preview_endpoint,
)


def _identifier(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise PreviewRequestError(400)
    return _id(int(value))


def _dates(fields, *names):
    for name in names:
        if name in fields:
            value = fields[name]
            fields[name] = None if value is None or value == "" else _date(value)


@preview_endpoint("GET", "POST")
def collection(request):
    if request.method == "GET":
        query = _query(request, {"project_id", "as_of", "page"})
        return _private_export_status(list_receivables(
            project_id=_identifier(query.get("project_id", "")),
            as_of=_date(query["as_of"]) if "as_of" in query else timezone.localdate(),
            page=_identifier(query.get("page", "1")),
        ))
    data = _body(request, {"project_id", "request_key", "receivable_no", "amount"}, {
        "recognized_on", "due_on", "opening_as_of", "business_period_month", "source_record_key",
        "source_system_code", "source_line_key", "settlement_feedback_id",
    })
    _dates(data, "recognized_on", "due_on", "opening_as_of", "business_period_month")
    data["project_id"] = _id(data["project_id"])
    if data.get("settlement_feedback_id") is not None:
        data["settlement_feedback_id"] = _id(data["settlement_feedback_id"])
    return _private_export_status(receivable_payload(record_receivable(**data)))


@preview_endpoint("GET")
def detail(request, receivable_id):
    query = _query(request, {"as_of"})
    return _private_export_status(get_receivable(
        _id(receivable_id), as_of=_date(query["as_of"]) if "as_of" in query else timezone.localdate(),
    ))


@preview_endpoint("POST")
def opening_import(request):
    data = _body(request, {"project_id", "opening_as_of", "rows"})
    rows = data["rows"]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PreviewRequestError(400)
    for row in rows:
        _dates(row, "recognized_on", "due_on", "business_period_month")
    imported = import_opening_receivables(project_id=_id(data["project_id"]),
                                          opening_as_of=_date(data["opening_as_of"]), rows=rows)
    return _private_export_status({"results": [receivable_payload(row) for row in imported]})


@preview_endpoint("POST")
def complete(request, receivable_id):
    data = _body(request, {"recognized_on", "due_on", "source_record_key"})
    _dates(data, "recognized_on", "due_on")
    return _private_export_status(receivable_payload(complete_receivable(_id(receivable_id), **data)))


@preview_endpoint("POST")
def confirm(request, receivable_id):
    _body(request, set())
    return _private_export_status(receivable_payload(confirm_receivable(_id(receivable_id))))


@preview_endpoint("POST")
def allocate(request, receivable_id):
    data = _body(request, {"request_key", "receipt_id", "effective_on", "amount"})
    data["receipt_id"] = _id(data["receipt_id"])
    data["effective_on"] = _date(data["effective_on"])
    return _private_export_status(movement_payload(allocate_receivable(_id(receivable_id), **data)))


@preview_endpoint("POST")
def reverse(request, receivable_id):
    data = _body(request, {"request_key", "allocation_id", "effective_on", "amount"}, {"refund_id"})
    data["allocation_id"] = _id(data["allocation_id"])
    data["effective_on"] = _date(data["effective_on"])
    if data.get("refund_id") is not None:
        data["refund_id"] = _id(data["refund_id"])
    return _private_export_status(movement_payload(reverse_receivable(_id(receivable_id), **data)))


urlpatterns = [
    path("api/preview/receivables/", collection),
    path("api/preview/receivables/opening-import/", opening_import),
    path("api/preview/receivables/<int:receivable_id>/", detail),
    path("api/preview/receivables/<int:receivable_id>/complete/", complete),
    path("api/preview/receivables/<int:receivable_id>/confirm/", confirm),
    path("api/preview/receivables/<int:receivable_id>/allocate/", allocate),
    path("api/preview/receivables/<int:receivable_id>/reverse/", reverse),
]
