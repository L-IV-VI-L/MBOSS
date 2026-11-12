"""隔离预览的人员成本分摊批次及合计。"""

from django.db.models import Exists, OuterRef
from django.http import JsonResponse
from django.urls import path

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.org.models import Department
from apps.pm.allocation_models import LaborAllocationBatch, LaborAllocationSource
from apps.pm.models import ConfirmationStatus, Project
from apps.pm.services.allocations import (
    MAX_DESTINATIONS, MAX_SOURCES, SUGGESTION_ROLES, confirm_labor_allocation_batch, record_labor_allocation_batch,
    suggest_labor_allocation,
)
from apps.pm.services.operations import MANAGEMENT_ROLE_NAMES, ROOM_ROLE_NAMES
from apps.pm.tests.business_preview_urls import MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint


def _month(value):
    month = _date(value)
    if month.day != 1:
        raise PreviewRequestError(400)
    return month


def _batch(row):
    return {"id": row.pk, "batch_code": row.batch_code, "revision_no": row.revision_no, "coverage_code": row.coverage_code,
            "department_id": row.department_id, "rule_version": row.rule_version, "status_code": row.status_code,
            "source_count": row.coverage_snapshot.get("source_count"), "source_cost_total": _decimal_text(row.source_cost_total),
            "allocated_total": _decimal_text(row.allocated_total), "unallocated_total": _decimal_text(row.unallocated_total),
            "rounding_difference": _decimal_text(row.rounding_difference)}


def _sources(items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_SOURCES:
        raise PreviewRequestError(400)
    sources = []
    for item in items:
        required = {"employee_month_cost_id", "personnel_group_code", "basis_note", "destinations"}
        allowed = required | {"rounding_remainder_line", "suggestion"}
        if not isinstance(item, dict) or item.keys() - allowed or not required <= item.keys():
            raise PreviewRequestError(400)
        raw_rows = item["destinations"]
        if not isinstance(raw_rows, list) or len(raw_rows) > MAX_DESTINATIONS:
            raise PreviewRequestError(400)
        rows = []
        for row in raw_rows:
            allowed_row = {"project_id", "department_id", "allocated_amount", "allocation_ratio", "numerator", "denominator", "basis_note"}
            if not isinstance(row, dict) or row.keys() - allowed_row:
                raise PreviewRequestError(400)
            rows.append({key: _id(value) if key.endswith("_id") else _text(value, 4000 if key == "basis_note" else 48)
                         for key, value in row.items()})
        source = {"employee_month_cost_id": _id(item["employee_month_cost_id"]),
                  "personnel_group_code": _text(item["personnel_group_code"], 32),
                  "basis_note": _text(item["basis_note"], 4000), "destinations": rows}
        if "rounding_remainder_line" in item:
            source["rounding_remainder_line"] = _id(item["rounding_remainder_line"])
        if "suggestion" in item:
            adopted = item["suggestion"]
            if not isinstance(adopted, dict) or adopted.keys() != {"basis", "digest"}:
                raise PreviewRequestError(400)
            source["suggestion"] = {"basis": adopted["basis"], "digest": _text(adopted["digest"], 64)}
        sources.append(source)
    return sources


@preview_endpoint("GET", "POST")
def allocations(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        if "period_month" not in query:
            raise PreviewRequestError(400)
        month = _month(query["period_month"])
        newer = EmployeeMonthCost.objects.filter(employee_id=OuterRef("employee_id"), period_month=month,
                                                status_code=ConfirmationStatus.CONFIRMED, revision_no__gt=OuterRef("revision_no"))
        costs = EmployeeMonthCost.objects.filter(period_month=month, status_code=ConfirmationStatus.CONFIRMED).filter(
            ~Exists(newer),
        ).select_related("employee").order_by("employee__full_name", "id")
        batches = LaborAllocationBatch.objects.filter(period_month=month).order_by("-id")[:MAX_ROWS]
        return JsonResponse({
            "items": [_batch(row) for row in batches],
            "costs": [{"id": row.pk, "department_id": row.department_id,
                       "label": f"{row.employee.full_name} · 成本第 {row.revision_no} 版"} for row in costs[:MAX_ROWS]],
            "projects": list(Project.objects.order_by("name", "id").values("id", "name", "project_code")[:MAX_ROWS]),
            "departments": list(Department.objects.order_by("name", "id").values("id", "name")[:MAX_ROWS]),
            "groups": [{"value": value, "label": label} for value, label in LaborAllocationSource.Group.choices],
            "suggestion_roles": [
                {"value": code, "label": (ROOM_ROLE_NAMES | MANAGEMENT_ROLE_NAMES | {"PROJECT_LEAD": "项目负责人"})[code]}
                for code in SUGGESTION_ROLES
            ],
        })
    _query(request, set())
    data = _body(request, {"batch_code", "period_month", "rule_version", "coverage_code", "sources"},
                 {"department_id", "supersedes_id", "change_reason"})
    row = record_labor_allocation_batch(
        batch_code=_text(data["batch_code"], 64), period_month=_month(data["period_month"]), rule_version=_text(data["rule_version"], 64),
        coverage_code=_text(data["coverage_code"], 32), department_id=_id(data["department_id"]) if "department_id" in data else None,
        sources=_sources(data["sources"]), supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
        change_reason=_text(data["change_reason"], 4000) if "change_reason" in data else None,
    )
    return JsonResponse(_batch(row), status=201)


@preview_endpoint("POST")
def suggestion(request):
    _query(request, set())
    payload = _body(request, {"employee_month_cost_id", "period_month", "basis"}, {"department_id"})
    return JsonResponse(suggest_labor_allocation(
        employee_month_cost_id=_id(payload["employee_month_cost_id"]), period_month=_month(payload["period_month"]),
        department_id=_id(payload["department_id"]) if "department_id" in payload else None, basis=payload["basis"],
    ))


@preview_endpoint("POST")
def confirm(request, batch_id):
    _query(request, set())
    _body(request, set())
    return JsonResponse(_batch(confirm_labor_allocation_batch(_id(batch_id))))


urlpatterns = [
    path("api/preview/labor-allocations/", allocations),
    path("api/preview/labor-allocations/suggestion/", suggestion),
    path("api/preview/labor-allocations/<int:batch_id>/confirm/", confirm),
]
