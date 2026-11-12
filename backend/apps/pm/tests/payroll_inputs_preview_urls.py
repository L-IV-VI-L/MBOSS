"""隔离预览中的工资标准和社保账单登记及复核。"""

from calendar import monthrange
from datetime import timedelta

from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.urls import path

from apps.hr.models import Employee, Employment, RecordStatus, SocialInput, WageStandard
from apps.hr.services.payroll_inputs import (
    _confirmed_standards, _effective_windows,
    confirm_social_input, confirm_wage_standard,
    get_social_input_amounts, get_social_input_item_amounts, get_wage_standard_item_amount,
    record_social_input, record_wage_standard,
)
from apps.hr.services.payroll_social_import import (
    MAX_CSV_BYTES as MAX_SOCIAL_CSV_BYTES,
    SOCIAL_IMPORT_COLUMNS,
    commit_social_import,
    preflight_social_import,
)
from apps.hr.services.payroll_wage_import import (
    WAGE_IMPORT_FILENAME, build_wage_import_template, commit_wage_import, preflight_wage_import,
)
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _private_csv, _private_export_status, _query, _text,
    _today, preview_endpoint,
)
from kit.workbook_import import WORKBOOK_JSON_BYTES


SOURCE = {"source_system_code": 32, "source_record_key": 128, "source_version_key": 64}
OPTIONAL_SOURCE = {"source_line_key": 64, "source_reference": 255, "change_reason": 4000}
TOTALS = ("contribution_base", "personal_amount", "employer_amount")


def _details(payload, fields):
    return {field: _text(payload[field], size) for field, size in fields.items() if field in payload}


def _source(payload):
    values = _details(payload, {**SOURCE, **OPTIONAL_SOURCE})
    if "supersedes_id" in payload:
        values["supersedes_id"] = _id(payload["supersedes_id"])
    return values


def _shared_record(record):
    return {
        "id": record.id, "status_code": record.status_code, "source_system_code": record.source_system_code,
        "source_record_key": record.source_record_key, "source_version_key": record.source_version_key,
        "source_line_key": record.source_line_key, "source_reference": record.source_reference,
        "change_reason": record.change_reason,
    }


def _wage_payload(standard, windows):
    effective = windows.get(standard.id)
    return {
        **_shared_record(standard), "version_no": standard.version_no, "employment_id": standard.employment_id,
        "employee_no": standard.employment.employee_no if standard.employment_id else None,
        "valid_from": standard.valid_from, "valid_to": standard.valid_to,
        "effective_from": effective[0] if effective else None, "effective_to": effective[1] if effective else None,
        "items": [{
            "item_code": item.item_code, "item_name_snapshot": item.item_name_snapshot,
            "attendance_policy_code": item.attendance_policy_code,
            "amount": _decimal_text(get_wage_standard_item_amount(item)), "display_order": item.display_order,
        } for item in standard.items.all()],
    }


def _social_payload(record, latest):
    totals = get_social_input_amounts(record)
    items = []
    for row in record.items.all():
        amounts = get_social_input_item_amounts(row)
        items.append({
            "insurance_code": row.insurance_code, "payer_code": row.payer_code,
            "base_amount": _decimal_text(amounts.base_amount), "rate": _decimal_text(amounts.rate),
            "amount": _decimal_text(amounts.amount),
        })
    return {
        **_shared_record(record), "period_month": record.period_month, "revision_no": record.revision_no,
        "detail_level_code": record.detail_level_code, "is_latest": record.id == latest,
        **{field: _decimal_text(getattr(totals, field)) for field in TOTALS}, "items": items,
    }


@preview_endpoint("GET")
def context(request):
    query = _query(request, {"employee_id", "period_month"})
    today = _today()
    month = _date(query["period_month"]) if "period_month" in query else today.replace(day=1)
    if month.day != 1 or month.year == 9999 and month.month == 12:
        raise PreviewRequestError(400)
    end = month + timedelta(days=monthrange(month.year, month.month)[1])
    employees = list(Employee.objects.order_by("full_name", "id").values("id", "full_name")[:MAX_ROWS])
    choices = [{"id": item["id"], "name": item["full_name"]} for item in employees]
    data = {"today": today, "period_month": month, "employees": choices, "employments": [], "standards": [], "social": []}
    if "employee_id" not in query:
        return JsonResponse(data, headers={"Cache-Control": "no-store"})
    try:
        employee_id = _id(int(query["employee_id"]))
    except ValueError:
        raise PreviewRequestError(400) from None
    if not Employee.objects.filter(pk=employee_id).exists():
        raise PreviewRequestError(404)
    jobs = Employment.objects.filter(employee_id=employee_id, status_code=RecordStatus.CONFIRMED).order_by("-hired_on", "-id")
    data["employments"] = list(jobs.values("id", "employee_no", "hired_on", "left_on")[:MAX_ROWS])
    windows = {row.id: (start, stop) for row, start, stop in _effective_windows(_confirmed_standards(employee_id))}
    wages = WageStandard.objects.filter(employee_id=employee_id, valid_from__lt=end).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gt=month),
    ).select_related("employment").prefetch_related("items").order_by("-valid_from", "-version_no")
    data["standards"] = [_wage_payload(standard, windows) for standard in wages[:MAX_ROWS]]
    bills = list(SocialInput.objects.filter(employee_id=employee_id, period_month=month).prefetch_related("items").order_by("-revision_no")[:MAX_ROWS])
    data["social"] = [_social_payload(record, bills[0].id) for record in bills]
    return JsonResponse(data, headers={"Cache-Control": "no-store"})


def _rows(items, kind):
    if not isinstance(items, list) or len(items) > MAX_ROWS:
        raise PreviewRequestError(400)
    if kind == "wage":
        required = {"item_code": 32, "item_name_snapshot": 64, "amount": 48}
        optional = {"attendance_policy_code": 32}
    else:
        required = {"insurance_code": 32, "payer_code": 32, "amount": 48}
        optional = {"base_amount": 48, "rate": 48}
    result = []
    for item in items:
        if not isinstance(item, dict) or not required.keys() <= item.keys() or item.keys() - required.keys() - optional.keys():
            raise PreviewRequestError(400)
        result.append(_details(item, {**required, **optional}))
    return result


@preview_endpoint("POST")
def wage_standards(request):
    _query(request, set())
    data = _body(request, {"employee_id", "valid_from", "items", *SOURCE}, {
        "employment_id", "valid_to", "supersedes_id", *OPTIONAL_SOURCE,
    })
    record = record_wage_standard(
        employee_id=_id(data["employee_id"]), employment_id=_id(data["employment_id"]) if "employment_id" in data else None,
        valid_from=_date(data["valid_from"]), valid_to=_date(data["valid_to"]) if "valid_to" in data else None,
        items=_rows(data["items"], "wage"), **_source(data),
    )
    return JsonResponse({"id": record.id, "status_code": record.status_code}, status=201)


@preview_endpoint("POST")
def social_inputs(request):
    _query(request, set())
    data = _body(request, {"employee_id", "period_month", *SOURCE}, {
        "supersedes_id", "items", "detail_level_code", *OPTIONAL_SOURCE, *TOTALS,
    })
    amounts = _details(data, {field: 48 for field in TOTALS})
    record = record_social_input(
        employee_id=_id(data["employee_id"]), period_month=_date(data["period_month"]),
        detail_level_code=_text(data.get("detail_level_code", "TOTAL_ONLY"), 32),
        items=_rows(data.get("items", []), "social"), **_source(data), **amounts,
    )
    return JsonResponse({"id": record.id, "status_code": record.status_code}, status=201)


@preview_endpoint("POST")
def confirm_record(request, record_id, kind):
    _query(request, set())
    data = _body(request, {"employee_id"})
    identifier = _id(record_id)
    model, operation = (WageStandard, confirm_wage_standard) if kind == "wage" else (SocialInput, confirm_social_input)
    if not model.objects.filter(pk=identifier, employee_id=_id(data["employee_id"])).exists():
        raise PreviewRequestError(404)
    record = operation(identifier)
    return JsonResponse({"id": record.id, "status_code": record.status_code})


@preview_endpoint("GET")
def social_import_template(request):
    _query(request, set())
    return _private_csv("\ufeff" + ",".join(SOCIAL_IMPORT_COLUMNS) + "\r\n", "mboss-social-totals-v1.csv")


def _social_import_request(request, *, commit=False):
    _query(request, set())
    required = {"period_month", "source_record_key", "source_version_key", "source_reference", "csv_text"}
    if commit:
        required.add("preview_token")
    data = _body(request, required, max_bytes=3 * MAX_SOCIAL_CSV_BYTES + 4096)
    params = {
        "period_month": _date(data["period_month"]),
        **_details(data, {"source_record_key": 128, "source_version_key": 64, "source_reference": 255}),
        "csv_text": data["csv_text"],
    }
    if commit:
        report = commit_social_import(**params, preview_token=_text(data["preview_token"], 64))
    else:
        report = preflight_social_import(**params)
    return _private_export_status(report)


@preview_endpoint("POST")
def social_import_preflight(request):
    return _social_import_request(request)


@preview_endpoint("POST")
def social_import_commit(request):
    return _social_import_request(request, commit=True)


@preview_endpoint("GET")
def wage_import_template(request):
    _query(request, set())
    response = HttpResponse(
        build_wage_import_template(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{WAGE_IMPORT_FILENAME}"'
    response["Cache-Control"] = "private, no-store"
    return response


def _wage_import_request(request, *, commit=False):
    _query(request, set())
    required = {"source_record_key", "source_version_key", "workbook_data"}
    if commit:
        required.add("preview_token")
    data = _body(request, required, {"source_reference"}, max_bytes=WORKBOOK_JSON_BYTES)
    params = {
        **_details(data, {"source_record_key": 128, "source_version_key": 64, "source_reference": 255}),
        "workbook_data": data["workbook_data"],
    }
    if commit:
        report = commit_wage_import(**params, preview_token=_text(data["preview_token"], 64))
    else:
        report = preflight_wage_import(**params)
    return _private_export_status(report)


@preview_endpoint("POST")
def wage_import_preflight(request):
    return _wage_import_request(request)


@preview_endpoint("POST")
def wage_import_commit(request):
    return _wage_import_request(request, commit=True)


urlpatterns = [
    path("api/preview/payroll-inputs/", context),
    path("api/preview/wage-standards/", wage_standards),
    path("api/preview/social-inputs/", social_inputs),
    path("api/preview/wage-standards/<int:record_id>/confirm/", confirm_record, {"kind": "wage"}),
    path("api/preview/social-inputs/<int:record_id>/confirm/", confirm_record, {"kind": "social"}),
    path("api/preview/payroll-inputs/social-import/template/", social_import_template),
    path("api/preview/payroll-inputs/social-import/preflight/", social_import_preflight),
    path("api/preview/payroll-inputs/social-import/commit/", social_import_commit),
    path("api/preview/payroll-inputs/wage-import/template/", wage_import_template),
    path("api/preview/payroll-inputs/wage-import/preflight/", wage_import_preflight),
    path("api/preview/payroll-inputs/wage-import/commit/", wage_import_commit),
]
