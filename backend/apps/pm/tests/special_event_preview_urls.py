"""隔离回环预览中的 HR 专项事实登记及复核。"""

from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.urls import path

from apps.hr.models import Employee, Employment, RecordStatus, SpecialEvent
from apps.hr.services.special_events import confirm_special_event, record_special_event
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, _today, preview_endpoint,
)


REQUIRED = {"event_type_code", "period_month", "occurred_on", "source_system_code", "source_record_key", "source_version_key"}
ID_FIELDS = ("recruited_employment_id", "recruiter_employee_id", "beneficiary_employment_id", "supersedes_id")
MONEY_FIELDS = ("received_reward_amount", "project_expense_amount", "pool_amount", "manual_amount")
TEXT_FIELDS = {
    "source_line_key": 64, "source_reference": 255, "recruitment_grade_code": 32,
    "event_description": 4000, "correction_reason": 4000,
}
SOURCE_SYSTEMS = [
    {"value": "MANUAL", "label": "人工"},
    {"value": "HR", "label": "人力资源"},
    {"value": "FINANCE", "label": "财务"},
    {"value": "PM", "label": "项目管理"},
    {"value": "IMPORT", "label": "受控导入"},
]


def _payload(record):
    return {
        "id": record.id, "status_code": record.status_code, "event_type_code": record.event_type_code,
        "occurred_on": record.occurred_on, "period_month": record.period_month,
        "event_key": record.event_key, "revision_no": record.revision_no,
        "source_system_code": record.source_system_code, "source_record_key": record.source_record_key,
        "source_version_key": record.source_version_key, "source_line_key": record.source_line_key,
        "source_reference": record.source_reference, "recruited_employment_id": record.recruited_employment_id,
        "recruiter_employee_id": record.recruiter_employee_id, "beneficiary_employment_id": record.beneficiary_employment_id,
        "recruited_name": record.recruited_employment.employee.full_name if record.recruited_employment_id else None,
        "recruiter_name": record.recruiter_employee.full_name if record.recruiter_employee_id else None,
        "beneficiary_name": record.beneficiary_employment.employee.full_name if record.beneficiary_employment_id else None,
        "milestone_days": record.milestone_days, "recruitment_grade_code": record.recruitment_grade_code,
        "event_description": record.event_description, "correction_reason": record.remark,
        **{field: _decimal_text(getattr(record, field)) for field in MONEY_FIELDS},
        "is_latest": not record.has_newer, "is_effective": record.status_code == RecordStatus.CONFIRMED and not record.has_newer_confirmed,
    }


@preview_endpoint("GET")
def special_event_options(request):
    """只提供指定事实日可关联的任用选项。"""
    query = _query(request, {"occurred_on"})
    day = _date(query["occurred_on"]) if "occurred_on" in query else _today()
    jobs = Employment.objects.filter(
        status_code=RecordStatus.CONFIRMED, hired_on__lte=day,
    ).filter(Q(left_on__isnull=True) | Q(left_on__gte=day)).select_related("employee").order_by("employee__full_name", "id")
    employees = Employee.objects.order_by("full_name", "id").values("id", "full_name")[:MAX_ROWS]
    return JsonResponse({
        "today": _today(),
        "event_types": [{"value": value, "label": label} for value, label in SpecialEvent.Type.choices],
        "source_systems": SOURCE_SYSTEMS,
        "employments": [
            {"id": job.pk, "employee_id": job.employee_id, "name": job.employee.full_name, "employee_no": job.employee_no}
            for job in jobs[:MAX_ROWS]
        ],
        "employees": [{"id": employee["id"], "name": employee["full_name"]} for employee in employees],
    })


@preview_endpoint("GET", "POST")
def special_events(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        month = _date(query["period_month"]) if "period_month" in query else _today().replace(day=1)
        if month.day != 1:
            raise PreviewRequestError(400)
        newer = SpecialEvent.objects.filter(event_key=OuterRef("event_key"), revision_no__gt=OuterRef("revision_no"))
        records = SpecialEvent.objects.filter(period_month=month).select_related(
            "recruited_employment__employee", "recruiter_employee", "beneficiary_employment__employee",
        ).annotate(
            has_newer=Exists(newer), has_newer_confirmed=Exists(newer.filter(status_code=RecordStatus.CONFIRMED)),
        ).order_by("-occurred_on", "-id")
        return JsonResponse({"period_month": month, "items": [_payload(record) for record in records[:MAX_ROWS]]})

    _query(request, set())
    values = _body(request, REQUIRED, {*ID_FIELDS, *MONEY_FIELDS, *TEXT_FIELDS, "milestone_days"})
    details = {field: _id(values[field]) for field in ID_FIELDS if field in values}
    details.update({field: _text(values[field], 48) for field in MONEY_FIELDS if field in values})
    details.update({field: _text(values[field], maximum) for field, maximum in TEXT_FIELDS.items() if field in values})
    if "milestone_days" in values:
        details["milestone_days"] = _id(values["milestone_days"])
    event = record_special_event(
        event_type_code=_text(values["event_type_code"], 32),
        period_month=_date(values["period_month"]), occurred_on=_date(values["occurred_on"]),
        source_system_code=_text(values["source_system_code"], 32),
        source_record_key=_text(values["source_record_key"], 128),
        source_version_key=_text(values["source_version_key"], 64), **details,
    )
    return JsonResponse({"id": event.id, "status_code": event.status_code, "revision_no": event.revision_no}, status=201)


@preview_endpoint("POST")
def confirm(request, event_id):
    _query(request, set())
    _body(request, set())
    event = confirm_special_event(_id(event_id))
    return JsonResponse({"id": event.id, "status_code": event.status_code, "revision_no": event.revision_no})


urlpatterns = [
    path("api/preview/special-event-options/", special_event_options),
    path("api/preview/special-events/", special_events),
    path("api/preview/special-events/<int:event_id>/confirm/", confirm),
]
