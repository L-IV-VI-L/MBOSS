"""仅在隔离业务预览核对和确认 HR 人员月成本。"""

from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.urls import path

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.payroll_input_models import SocialInput
from apps.hr.payroll_models import PayrollRecord
from apps.hr.services.employee_costs import (
    EmployerSocialAllocation, _jobs, _payload as _cost_payload, confirm_employee_month_cost,
    get_employee_month_cost_amount, get_employee_month_cost_line_details, prepare_employee_month_cost,
)
from apps.hr.services.hr_exports import (
    export_employee_month_costs_csv, get_employee_costs_export_status, list_employee_cost_export_departments,
)
from apps.hr.services.payroll_inputs import get_social_input_amounts
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _monthly_export_query,
    _private_csv, _private_export_status, _query, _text, preview_endpoint,
)


CONFIRMED = RecordStatus.CONFIRMED


def _result(cost):
    return {
        "id": cost.pk, "employee_id": cost.employee_id, "employee_name": cost.employee.full_name,
        "period_month": cost.period_month, "department_name": cost.department.name if cost.department_id else None,
        "cost_amount": _decimal_text(get_employee_month_cost_amount(cost)), "status_code": cost.status_code,
        "revision_no": cost.revision_no, "incomplete_reason": cost.incomplete_reason, "is_latest": not hasattr(cost, "successor"),
    }


def _choices(employee_id, month):
    if employee_id is None:
        return {"payrolls": [], "social_inputs": [], "employments": []}
    frozen = PayrollRecord.objects.filter(gross_confirmed_at__isnull=False).exclude(status_code=RecordStatus.VOID)
    frozen = frozen.exclude(batch__status_code=RecordStatus.VOID)
    newer = frozen.filter(employee_id=OuterRef("employee_id"), employment_id=OuterRef("employment_id"),
                          batch__batch_code=OuterRef("batch__batch_code"), batch__revision_no__gt=OuterRef("batch__revision_no"))
    payrolls = frozen.filter(employee_id=employee_id, batch__period_month=month, employment__status_code=CONFIRMED, currency_code="CNY")
    payrolls = list(payrolls.exclude(Exists(newer)).select_related("batch", "employment").order_by("batch__batch_code", "employment_id")[:MAX_ROWS])
    jobs = _jobs(employee_id, month) | {row.employment_id for row in payrolls}
    employments = Employment.objects.filter(pk__in=jobs).order_by("hired_on", "id")[:MAX_ROWS]
    social = SocialInput.objects.filter(employee_id=employee_id, period_month=month, status_code=CONFIRMED).order_by("-revision_no").first()
    social_choices = []
    if social is not None:
        amount = _decimal_text(get_social_input_amounts(social).employer_amount)
        social_choices.append({"id": social.pk, "label": f"{month:%Y-%m} · V{social.revision_no} · 单位社保 {amount if amount is not None else '待补齐'}",
                               "employer_amount": amount})
    return {
        "payrolls": [{"id": row.pk, "employment_id": row.employment_id,
                      "label": f"{row.employment.employee_no} · {row.batch.batch_code} V{row.batch.revision_no} · 应发已确认"}
                     for row in payrolls],
        "social_inputs": social_choices,
        "employments": [{"id": row.pk, "label": f"{row.employee_no} · {row.hired_on} 至 {row.left_on or '在职'}"}
                        for row in employments],
    }


def _optional_employee(query):
    if "employee_id" not in query:
        return None
    try:
        return _id(int(query["employee_id"]))
    except ValueError:
        raise PreviewRequestError(400) from None


@preview_endpoint("GET", "POST")
def costs(request):
    if request.method == "GET":
        query = _query(request, {"period_month", "employee_id"})
        month = _date(query.get("period_month"))
        if month.day != 1:
            raise PreviewRequestError(400)
        employee_id = _optional_employee(query)
        rows = EmployeeMonthCost.objects.filter(period_month=month)
        if employee_id is not None:
            rows = rows.filter(employee_id=employee_id)
        rows = rows.select_related("employee", "department", "successor").order_by("-id")[:MAX_ROWS]
        people = Employee.objects.filter(Q(record_state_code=Employee.State.ACTIVE) | Q(monthly_costs__period_month=month))
        people = people.distinct().order_by("full_name", "id")[:MAX_ROWS]
        return JsonResponse({"items": [_result(row) for row in rows], "export_departments": list_employee_cost_export_departments(month),
                             "employees": [{"id": person.pk, "label": person.full_name} for person in people], **_choices(employee_id, month)})
    _query(request, set())
    body = _body(request, {"employee_id", "period_month", "payroll_record_ids"},
                 {"social_input_id", "employer_allocations", "supersedes_id", "correction_reason"})
    ids = body["payroll_record_ids"]
    if not isinstance(ids, list) or len(ids) > MAX_ROWS:
        raise PreviewRequestError(400)
    raw_allocations = body.get("employer_allocations", [])
    if not isinstance(raw_allocations, list) or len(raw_allocations) > MAX_ROWS:
        raise PreviewRequestError(400)
    allocations = []
    for item in raw_allocations:
        if not isinstance(item, dict) or item.keys() != {"employment_id", "amount", "basis_reference"}:
            raise PreviewRequestError(400)
        allocations.append(EmployerSocialAllocation(
            _id(item["employment_id"]), _text(item["amount"], 32), _text(item["basis_reference"], 2000),
        ))
    result = prepare_employee_month_cost(
        employee_id=_id(body["employee_id"]), period_month=_date(body["period_month"]), payroll_record_ids=[_id(value) for value in ids],
        social_input_id=_id(body["social_input_id"]) if "social_input_id" in body else None, employer_allocations=allocations,
        supersedes_id=_id(body["supersedes_id"]) if "supersedes_id" in body else None,
        correction_reason=_text(body["correction_reason"], 2000) if "correction_reason" in body else None,
    )
    return JsonResponse(_result(result), status=201)


@preview_endpoint("GET")
def details(request, cost_id):
    _query(request, set())
    cost = EmployeeMonthCost.objects.filter(pk=_id(cost_id)).select_related("employee", "department", "successor").first()
    if cost is None:
        raise PreviewRequestError(404)
    return JsonResponse({**_result(cost), "request": _cost_payload(cost)["request"], "lines": [
        {"id": line.pk, "component": line.get_cost_component_code_display(), "employment_no": line.employment.employee_no if line.employment_id else None,
         "source_id": line.payroll_record_id or line.social_input_id or line.adjustment_id,
         **get_employee_month_cost_line_details(line)} for line in cost.lines.select_related("employment")
    ]})


@preview_endpoint("POST")
def confirm(request, cost_id):
    _query(request, set())
    _body(request, set())
    return JsonResponse(_result(confirm_employee_month_cost(_id(cost_id))))


@preview_endpoint("GET")
def export_status(request):
    selection = _monthly_export_query(request, "department_id", "cost_id")
    return _private_export_status(get_employee_costs_export_status(**selection))


@preview_endpoint("GET")
def export_csv(request):
    selection = _monthly_export_query(request, "department_id", "cost_id")
    month = selection["period_month"].strftime("%Y-%m")
    scope = f"cost-{selection['cost_id']}" if "cost_id" in selection else f"department-{selection.get('department_id', '')}"
    return _private_csv(export_employee_month_costs_csv(**selection), f"employee-costs-{month}-{scope}.csv")


urlpatterns = [
    path("api/preview/employee-costs/", costs),
    path("api/preview/employee-costs/export/", export_status),
    path("api/preview/employee-costs/export.csv", export_csv),
    path("api/preview/employee-costs/<int:cost_id>/", details),
    path("api/preview/employee-costs/<int:cost_id>/confirm/", confirm),
]
