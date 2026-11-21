"""隔离预览的按人档案、任职历史及试用转正入口。"""

from django.http import JsonResponse
from django.db.models import Q
from django.urls import path

from apps.hr.models import Assignment, Employee, EmployeePrivate, Employment, RecordStatus
from apps.hr.services.employee_profiles import CONTACT_LIMITS, read_employee_contacts, update_employee_profile
from apps.hr.services.employment import record_probation_plan, regularize_employment
from apps.hr.services.schedule_impact import list_employee_schedule_impact
from apps.pm.tests.business_preview_urls import MAX_ROWS, PreviewRequestError, _body, _date, _id, _query, _text, preview_endpoint


def _response(data, *, status=200):
    return JsonResponse(data, status=status, headers={"Cache-Control": "no-store"})


def _employment_data(job):
    return {
        "id": job.id, "employee_id": job.employee_id, "employee_no": job.employee_no, "hired_on": job.hired_on,
        "left_on": job.left_on, "probation_months": job.probation_months,
        "probation_ends_on": job.probation_ends_on, "regularized_on": job.regularized_on,
    }


def _history(job):
    records = job.assignments.filter(status_code=RecordStatus.CONFIRMED).select_related("manager_employee").order_by("-valid_from", "-id")
    return [{
        "id": row.id, "valid_from": row.valid_from, "valid_to": row.valid_to,
        "department_name": row.department_name_snapshot, "position_name": row.position_name,
        "job_title": row.job_title, "grade_code": row.grade_code, "position_grade_level": row.position_grade_level,
        "manager_name": row.manager_employee.full_name if row.manager_employee_id else None,
        "employment_type": row.get_employment_type_code_display(), "change_type": row.get_change_type_code_display(),
        "change_reason": row.change_reason,
    } for row in records[:MAX_ROWS]]


@preview_endpoint("GET", "POST")
def employee_profile(request, employee_id):
    employee_id = _id(employee_id)
    employee = Employee.objects.filter(pk=employee_id).first()
    if employee is None:
        raise PreviewRequestError(404)
    if request.method == "POST":
        _query(request, set())
        data = _body(request, set(), {"full_name", "contacts", "identity_type_code", "identity_number"})
        if not data or ("contacts" in data and not isinstance(data["contacts"], dict)):
            raise PreviewRequestError(400)
        update_employee_profile(
            employee_id=employee_id, full_name=_text(data["full_name"], 64) if "full_name" in data else None,
            contacts=data.get("contacts"),
            identity_type_code=_text(data["identity_type_code"], 32) if "identity_type_code" in data else None,
            identity_number=_text(data["identity_number"], 128) if "identity_number" in data else None,
        )
        return _response({"id": employee_id})
    query = _query(request, {"employment_id", "contacts"})
    if "contacts" in query and query["contacts"] != "1":
        raise PreviewRequestError(400)
    try:
        job_id = _id(int(query["employment_id"])) if "employment_id" in query else employee.latest_employment_id
    except ValueError:
        raise PreviewRequestError(400) from None
    job = None
    if job_id is not None:
        job = Employment.objects.filter(employee=employee, pk=job_id, status_code=RecordStatus.CONFIRMED).first()
        if job is None:
            raise PreviewRequestError(404)
    info = {"id": employee.id, "full_name": employee.full_name, "employment": _employment_data(job) if job else None,
            "assignments": _history(job) if job else [],
            "has_probation": bool(job and job.assignments.filter(status_code=RecordStatus.CONFIRMED,
                                                                 employment_type_code=Assignment.EmploymentType.PROBATION).exists())}
    if "contacts" in query:
        private = EmployeePrivate.objects.filter(employee=employee).annotate(
            identity_registered=Q(identity_ciphertext__isnull=False),
        ).values("identity_type_code", "identity_registered").first()
        info.update(
            contacts=read_employee_contacts(employee.id),
            identity_registered=bool(private and private["identity_registered"]),
            identity_type_code=private["identity_type_code"] if private else None,
        )
    return _response(info)


@preview_endpoint("POST")
def regularize(request, employment_id):
    _query(request, set())
    data = _body(request, {"effective_on"}, {"change_reason"})
    assignment = regularize_employment(
        employment_id=_id(employment_id), effective_on=_date(data["effective_on"]),
        change_reason=_text(data["change_reason"], 4000) if "change_reason" in data else None,
    )
    return _response({
        "id": assignment.id, "employee_id": assignment.employment.employee_id,
        "employee_no": assignment.employment.employee_no, "regularized_on": assignment.valid_from,
    })


@preview_endpoint("POST")
def probation_plan(request, employment_id):
    _query(request, set())
    data = _body(request, set(), {"probation_months", "probation_ends_on"})
    job = record_probation_plan(
        employment_id=_id(employment_id),
        probation_months=_id(data["probation_months"]) if "probation_months" in data else None,
        probation_ends_on=_date(data["probation_ends_on"]) if "probation_ends_on" in data else None,
    )
    return _response(_employment_data(job))


@preview_endpoint("GET")
def schedule_impact(request, employee_id):
    query = _query(request, {"employment_id", "date_from", "date_to", "page"})
    try:
        employment_id = _id(int(query.get("employment_id", "")))
        page = int(query.get("page", "1"))
    except ValueError:
        raise PreviewRequestError(400) from None
    result = list_employee_schedule_impact(
        employee_id=_id(employee_id), employment_id=employment_id, date_from=_date(query.get("date_from")),
        date_to=_date(query.get("date_to")), page=page,
    )
    if result is None:
        raise PreviewRequestError(404)
    return _response(result)


urlpatterns = [
    path("api/preview/employee-profiles/<int:employee_id>/", employee_profile),
    path("api/preview/employee-profiles/<int:employee_id>/schedule-impact/", schedule_impact),
    path("api/preview/employments/<int:employment_id>/regularize/", regularize),
    path("api/preview/employments/<int:employment_id>/probation-plan/", probation_plan),
]
