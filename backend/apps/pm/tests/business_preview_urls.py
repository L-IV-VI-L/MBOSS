"""只供隔离浏览器联验访问项目和人力资源服务的临时 URL 配置。"""

import json
import re
from datetime import date
from functools import wraps

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import include, path
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.hr.models import Assignment, Employee, Employment, MemberPlan, PerformancePlanVersion, Position, RecordStatus
from apps.hr.services.employment import (
    AssignmentDetails,
    hire_employee,
    leave_employment,
    rehire_employee,
    transfer_assignment,
)
from apps.hr.services.performance import MAX_SAMPLES, MAX_VARIABLES, SUPPORTED_ENGINE_VERSIONS, confirm_member_plan
from apps.hr.services.positions import create_position
from apps.hr.services.roster_search import list_roster_filter_options, search_roster
from apps.infra.api.protocol import error_payload
from apps.org.api.serializers import DepartmentOutput
from apps.org.models import Department
from apps.org.services.departments import create_department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, MonthlyTarget, Project, ProjectRoom
from apps.pm.services.operations import MANAGEMENT_ROLE_NAMES, ROOM_ROLE_NAMES, record_project_member
from apps.pm.services.projects import ProjectOpening, create_project


PREVIEW_DATABASE = re.compile(r"mboss_model_test_[a-f0-9]{12}")
MAX_BODY_BYTES = 64 * 1024
MAX_ROWS = 200
ASSIGNMENT_FIELDS = {"department_id", "position_id", "employment_type_code"}
ASSIGNMENT_OPTIONAL = {"position_grade_level"}


class PreviewRequestError(Exception):
    """表示可安全返回的请求状态。"""

    def __init__(self, status):
        self.status = status


def _error(status):
    return JsonResponse(error_payload(status), status=status)


def _private_export_status(payload):
    """隔离交付的范围和就绪信息不得缓存。"""
    response = JsonResponse(payload)
    response["Cache-Control"] = "private, no-store"
    return response


def _private_csv(content, filename):
    """发送已由业务服务完整核对的同源 CSV 附件。"""
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    return response


def _monthly_export_query(request, *scope_fields):
    """从允许的查询项选择明确月份及可选的版本或范围 ID。"""
    query = _query(request, {"period_month", *scope_fields})
    month = _date(query.get("period_month"))
    if month.day != 1:
        raise PreviewRequestError(400)
    try:
        selections = {name: _id(int(query[name])) for name in scope_fields if name in query}
    except ValueError:
        raise PreviewRequestError(400) from None
    return {"period_month": month, **selections}


def preview_endpoint(*methods):
    """仅允许启用了测试开关的回环服务操作当前隔离测试库。"""

    def decorate(view):
        protected_view = require_http_methods(methods)(csrf_protect(view))

        @wraps(view)
        def dispatch(request, *args, **kwargs):
            configured_name = settings.DATABASES["default"]["NAME"]
            active_name = connections["default"].settings_dict["NAME"]
            if (
                not getattr(settings, "MBOSS_BUSINESS_PREVIEW", False)
                or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}
                or not isinstance(configured_name, str)
                or not PREVIEW_DATABASE.fullmatch(configured_name)
                or active_name != configured_name
            ):
                raise Http404
            try:
                return protected_view(request, *args, **kwargs)
            except PreviewRequestError as exc:
                return _error(exc.status)
            except (ValidationError, IntegrityError):
                return _error(400)
            except DatabaseError:
                return _error(503)

        return dispatch

    return decorate


def _json_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("JSON 字段重复。")
    return values


def _reject_number(value):
    raise ValueError("十进制数值须使用文本。")


def _body(request, required, optional=(), *, max_bytes=MAX_BODY_BYTES):
    if request.content_type != "application/json":
        raise PreviewRequestError(415)
    data = request.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise PreviewRequestError(413)
    try:
        payload = json.loads(
            data, object_pairs_hook=_json_object, parse_float=_reject_number, parse_constant=_reject_number,
        )
    except (ValueError, RecursionError):
        raise PreviewRequestError(400) from None
    if not isinstance(payload, dict) or not required <= payload.keys() or payload.keys() - required - set(optional):
        raise PreviewRequestError(400)
    return payload


def _query(request, fields):
    query = request.GET
    if query.keys() - fields or any(len(query.getlist(field)) != 1 for field in query):
        raise PreviewRequestError(400)
    return query


def _text(value, maximum, *, blank=False):
    if not isinstance(value, str) or len(value) > maximum or (not blank and not value.strip()):
        raise PreviewRequestError(400)
    return value


def _date(value):
    if not isinstance(value, str):
        raise PreviewRequestError(400)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise PreviewRequestError(400) from None
    if parsed.isoformat() != value:
        raise PreviewRequestError(400)
    return parsed


def _id(value):
    if type(value) is not int or not 1 <= value <= (2**63 - 1):
        raise PreviewRequestError(400)
    return value


def _ids(values, maximum):
    if not isinstance(values, list) or not 1 <= len(values) <= maximum:
        raise PreviewRequestError(400)
    return tuple(_id(value) for value in values)


def _today():
    return timezone.localdate(timezone=timezone.get_default_timezone())


def _decimal_text(value):
    return format(value, "f") if value is not None else None


@preview_endpoint("GET")
def options(request):
    _query(request, set())
    today = _today()
    employees = Employee.objects.filter(record_state_code=Employee.State.ACTIVE).select_related(
        "latest_employment",
    ).order_by("full_name", "id")[:MAX_ROWS]
    plan_versions = PerformancePlanVersion.objects.filter(
        plan__is_active=True,
        engine_version__in=SUPPORTED_ENGINE_VERSIONS,
        status_code__in=(RecordStatus.DRAFT, RecordStatus.CONFIRMED),
    ).select_related("plan").order_by("plan__name", "-version_no")[:MAX_ROWS]
    return JsonResponse({
        "today": today,
        "target_month": today.replace(day=1),
        "clients": list(Client.objects.filter(status_code=Client.Status.ACTIVE).order_by("name", "id").values("id", "name")[:MAX_ROWS]),
        "departments": list(Department.objects.filter(is_active=True).order_by("name", "id").values("id", "name", "code")[:MAX_ROWS]),
        "positions": list(Position.objects.filter(is_active=True, department__is_active=True)
                          .order_by("department_id", "name", "id").values("id", "name", "code", "department_id")[:MAX_ROWS]),
        "rooms": list(LiveRoom.objects.filter(is_active=True).order_by("room_code").values("id", "name", "room_code")[:MAX_ROWS]),
        "employees": [
            {"id": employee.pk, "name": employee.full_name,
             "employee_no": employee.latest_employment.employee_no if employee.latest_employment_id else None}
            for employee in employees
        ],
        "plan_versions": [
            {"id": version.pk, "name": version.plan.name, "version_no": version.version_no,
             "input_codes": [entry["code"] for entry in version.input_schema], "role_merge_policy": version.role_merge_policy}
            for version in plan_versions
        ],
        "employment_types": [{"value": value, "label": label} for value, label in Assignment.EmploymentType.choices],
    })


@preview_endpoint("GET", "POST")
def departments(request):
    """列出部门主档，或在隔离环境登记一条部门。"""
    _query(request, set())
    if request.method == "GET":
        return JsonResponse({"departments": DepartmentOutput(Department.objects.all(), many=True).data})

    data = _body(request, {"name"}, {"code", "parent_id", "sort_order", "is_active"})
    parent_id = data.get("parent_id")
    sort_order = data.get("sort_order", 0)
    is_active = data.get("is_active", True)
    if type(sort_order) is not int or not 0 <= sort_order <= 2**31 - 1 or type(is_active) is not bool:
        raise PreviewRequestError(400)
    with transaction.atomic():
        department = create_department(
            code=_text(data["code"], 64) if "code" in data else "", name=_text(data["name"], 64),
            parent_id=_id(parent_id) if parent_id is not None else None, sort_order=sort_order, is_active=is_active,
        )
    return JsonResponse(DepartmentOutput(department).data, status=201)


@preview_endpoint("POST")
def positions(request):
    _query(request, set())
    data = _body(request, {"department_id", "name"}, {"code"})
    position = create_position(
        department_id=_id(data["department_id"]), code=_text(data["code"], 32) if "code" in data else "",
        name=_text(data["name"], 64),
    )
    return JsonResponse({
        "id": position.pk, "name": position.name, "code": position.code, "department_id": position.department_id,
    }, status=201)


def _project_query():
    return Project.objects.select_related("client", "department").prefetch_related(
        Prefetch(
            "room_links",
            queryset=ProjectRoom.objects.filter(status_code=ConfirmationStatus.CONFIRMED).select_related("room")
            .order_by("room__room_code", "id"),
            to_attr="preview_rooms",
        ),
        Prefetch(
            "monthly_targets",
            queryset=MonthlyTarget.objects.filter(status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no", "id"),
            to_attr="preview_targets",
        ),
    )


def _project_payload(project):
    target = next((entry for entry in project.preview_targets if entry.period_month == project.code_month), None)
    return {
        "id": project.pk,
        "project_code": project.project_code,
        "name": project.name,
        "client_name": project.client.name,
        "department_name": project.department.name,
        "starts_on": project.starts_on,
        "ends_on": project.ends_on,
        "status_code": project.status_code,
        "rooms": [{"id": link.pk, "name": link.room.name, "room_code": link.room.room_code} for link in project.preview_rooms],
        "target": {
            "period_month": target.period_month,
            "target_gsv": _decimal_text(target.target_gsv),
            "target_settlement": _decimal_text(target.target_settlement),
            "target_roi": _decimal_text(target.target_roi),
        } if target else None,
    }


def _opening(data):
    ends_on = data.get("ends_on")
    rate = data.get("commission_rate")
    amount = data.get("commission_amount")
    return ProjectOpening(
        client_id=_id(data["client_id"]),
        department_id=_id(data["department_id"]),
        name=_text(data["name"], 128),
        starts_on=_date(data["starts_on"]),
        ends_on=None if ends_on in (None, "") else _date(ends_on),
        status_code=_text(data.get("status_code", Project.Status.ONGOING), 32),
        assessment_note=_text(data.get("assessment_note", ""), 4000, blank=True),
        room_ids=_ids(data["room_ids"], 20),
        leader_id=_id(data["leader_id"]),
        host_ids=_ids(data["host_ids"], 5),
        target_month=_date(data["target_month"]),
        target_gsv=_text(data["target_gsv"], 48),
        target_settlement=_text(data["target_settlement"], 48),
        target_roi=_text(data["target_roi"], 48),
        base_service_fee=_text(data["base_service_fee"], 48),
        commission_rate=None if rate in (None, "") else _text(rate, 48),
        commission_amount=None if amount in (None, "") else _text(amount, 48),
        commission_note=_text(data.get("commission_note", ""), 4000, blank=True),
    )


@preview_endpoint("GET", "POST")
def projects(request):
    _query(request, set())
    if request.method == "GET":
        projects = _project_query().order_by("-id")[:MAX_ROWS]
        return JsonResponse({"items": [_project_payload(project) for project in projects]})
    data = _body(request, {
        "request_key", "client_id", "department_id", "name", "starts_on", "room_ids", "leader_id", "host_ids",
        "target_month", "target_gsv", "target_settlement", "target_roi", "base_service_fee",
    }, {"ends_on", "status_code", "assessment_note", "commission_rate", "commission_amount", "commission_note"})
    project = create_project(request_key=_text(data["request_key"], 64), opening=_opening(data))
    return JsonResponse(_project_payload(_project_query().get(pk=project.pk)), status=201)


@preview_endpoint("POST")
def project_management_members(request):
    """显式登记当前品牌的管理人员关系，方案匹配与人员登记分开。"""
    _query(request, set())
    data = _body(request, {"project_id", "employee_id", "role_code", "valid_from"}, {"valid_to"})
    role = _text(data["role_code"], 32)
    if role not in MANAGEMENT_ROLE_NAMES:
        raise PreviewRequestError(400)
    member = record_project_member(
        project_id=_id(data["project_id"]), employee_id=_id(data["employee_id"]), role_code=role,
        valid_from=_date(data["valid_from"]), valid_to=_date(data["valid_to"]) if "valid_to" in data else None,
    )
    return JsonResponse({"id": member.pk}, status=201)


@preview_endpoint("GET", "POST")
def bindings(request):
    if request.method == "GET":
        query = _query(request, {"project_room_id", "role_code"})
        try:
            room_id = _id(int(query.get("project_room_id", "")))
        except ValueError:
            raise PreviewRequestError(400) from None
        role_code = query.get("role_code")
        if role_code not in ROOM_ROLE_NAMES:
            raise PreviewRequestError(400)
        rows = MemberPlan.objects.filter(
            scope_code=MemberPlan.Scope.ROOM, project_room_id=room_id, role_code=role_code,
            status_code=RecordStatus.CONFIRMED, plan_version__status_code=RecordStatus.CONFIRMED,
        ).exclude(revisions__status_code=RecordStatus.CONFIRMED).select_related("plan", "plan_version")
        rows = rows.order_by("-valid_from", "-id")[:MAX_ROWS]
        return JsonResponse({"items": [{
            "id": row.pk, "plan_version_id": row.plan_version_id, "valid_from": row.valid_from, "valid_to": row.valid_to,
            "label": f"{row.plan.name} · 方案 V{row.plan_version.version_no} · 绑定 V{row.revision_no} · {row.valid_from}",
        } for row in rows]})
    _query(request, set())
    data = _body(request, {"version_id", "scope_code", "scope_id", "role_code", "valid_from", "samples"},
                 {"valid_to", "supersedes_id", "change_reason"})
    valid_to = data.get("valid_to")
    samples = data["samples"]
    if not isinstance(samples, list) or not 1 <= len(samples) <= MAX_SAMPLES:
        raise PreviewRequestError(400)
    for sample in samples:
        if not isinstance(sample, dict) or sample.keys() != {"inputs", "expected"}:
            raise PreviewRequestError(400)
        inputs = sample["inputs"]
        if not isinstance(inputs, dict) or len(inputs) > MAX_VARIABLES:
            raise PreviewRequestError(400)
        for code, value in inputs.items():
            _text(code, 48)
            _text(value, 48)
        _text(sample["expected"], 48)
    binding = confirm_member_plan(
        version_id=_id(data["version_id"]),
        scope_code=_text(data["scope_code"], 32),
        scope_id=_id(data["scope_id"]),
        role_code=_text(data["role_code"], 32),
        valid_from=_date(data["valid_from"]),
        valid_to=None if valid_to in (None, "") else _date(valid_to),
        samples=samples,
        supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
        change_reason=_text(data["change_reason"], 2000) if "change_reason" in data else None,
    )
    return JsonResponse({
        "id": binding.pk,
        "version_no": binding.plan_version.version_no,
        "actual": binding.trial_snapshot["samples"][0]["actual"],
    }, status=201)


def _roster_integer(value, minimum, maximum):
    """解析查询字符串内的有限整数，避免把空值或小数当作筛选值。"""
    if not re.fullmatch(r"-?[0-9]{1,19}", value) or not minimum <= (number := int(value)) <= maximum:
        raise PreviewRequestError(400)
    return number


@preview_endpoint("GET")
def roster_filter_options(request):
    query = _query(request, {"kind", "q"})
    return _private_export_status(list_roster_filter_options(
        kind=query.get("kind"), query=_text(query.get("q", ""), 128, blank=True).strip(),
    ))


@preview_endpoint("GET")
def roster(request):
    identifiers = {"department_id", "position_id", "project_id"}
    grades = {"grade_min", "grade_max"}
    dates = {"hired_from", "hired_to"}
    query = _query(request, identifiers | grades | dates | {"as_of", "q", "page", "employment_state"})
    as_of = _date(query["as_of"]) if "as_of" in query else _today()
    employment_state = query.get("employment_state", "ACTIVE")
    page_data = search_roster(
        as_of=as_of,
        employment_state=employment_state,
        search=_text(query.get("q", ""), 128, blank=True).strip(),
        page=_roster_integer(query.get("page", "1"), 1, 2**31 - 1),
        **{key: _roster_integer(query[key], 1, 2**63 - 1) for key in identifiers if key in query},
        **{key: _roster_integer(query[key], -(2**31), 2**31 - 1) for key in grades if key in query},
        **{key: _date(query[key]) for key in dates if key in query},
    )
    items = []
    for employment in page_data.pop("records"):
        assignment = employment.effective_assignments[0] if len(employment.effective_assignments) == 1 else None
        items.append({
            "id": employment.pk,
            "employee_id": employment.employee_id,
            "full_name": employment.employee.full_name,
            "employee_no": employment.employee_no,
            "hired_on": employment.hired_on,
            "left_on": employment.left_on,
            "department_id": assignment.department_id if assignment else None,
            "department_name": assignment.department_name_snapshot if assignment else None,
            "position_id": assignment.position_id if assignment else None,
            "position_name": assignment.position_name if assignment else None,
            "position_grade_level": assignment.position_grade_level if assignment else None,
            "employment_type_code": assignment.employment_type_code if assignment else None,
        })
    return _private_export_status({"as_of": as_of, "employment_state": employment_state, "items": items, **page_data})


def _assignment(data):
    return AssignmentDetails(
        department_id=_id(data["department_id"]),
        position_id=_id(data["position_id"]),
        position_name=None,
        employment_type_code=_text(data["employment_type_code"], 32),
        **{key: data[key] for key in ASSIGNMENT_OPTIONAL if key in data},
    )


def _employment_result(employment, status=200):
    return JsonResponse({
        "id": employment.pk, "employee_id": employment.employee_id, "employee_no": employment.employee_no,
    }, status=status)


@preview_endpoint("POST")
def employees(request):
    _query(request, set())
    data = _body(request, ASSIGNMENT_FIELDS | {"full_name", "hired_on"}, ASSIGNMENT_OPTIONAL)
    employment = hire_employee(
        full_name=_text(data["full_name"], 64),
        hired_on=_date(data["hired_on"]),
        assignment=_assignment(data),
    )
    return _employment_result(employment, status=201)


@preview_endpoint("POST")
def transfer(request, employment_id):
    _query(request, set())
    data = _body(request, ASSIGNMENT_FIELDS | {"effective_on"}, ASSIGNMENT_OPTIONAL | {"change_reason"})
    reason = data.get("change_reason")
    assignment = transfer_assignment(
        employment_id=_id(employment_id),
        effective_on=_date(data["effective_on"]),
        assignment=_assignment(data),
        change_reason=None if reason is None else _text(reason, 4000, blank=True),
    )
    return _employment_result(assignment.employment)


@preview_endpoint("POST")
def leave(request, employment_id):
    _query(request, set())
    data = _body(request, {"left_on"}, {"leave_reason"})
    reason = data.get("leave_reason")
    employment = leave_employment(
        employment_id=_id(employment_id),
        left_on=_date(data["left_on"]),
        leave_reason=None if reason is None else _text(reason, 4000, blank=True),
    )
    return _employment_result(employment)


@preview_endpoint("GET")
def former_employments(request):
    query = _query(request, {"employee_no"})
    employee_no = _text(query.get("employee_no"), 128).strip()
    employment = Employment.objects.filter(
        employee_no=employee_no,
        status_code=RecordStatus.CONFIRMED,
        left_on__isnull=False,
    ).select_related("employee").first()
    if employment is None:
        raise Http404
    return JsonResponse({
        "employee_id": employment.employee_id,
        "full_name": employment.employee.full_name,
        "employee_no": employment.employee_no,
        "left_on": employment.left_on,
    })


@preview_endpoint("POST")
def rehire(request, employee_id):
    _query(request, set())
    data = _body(request, ASSIGNMENT_FIELDS | {"hired_on"}, ASSIGNMENT_OPTIONAL)
    employment = rehire_employee(
        employee_id=_id(employee_id),
        hired_on=_date(data["hired_on"]),
        assignment=_assignment(data),
    )
    return _employment_result(employment, status=201)


urlpatterns = [
    path("", include("config.urls")),
    path("api/preview/options/", options),
    path("api/preview/departments/", departments),
    path("api/preview/positions/", positions),
    path("api/preview/projects/", projects),
    path("api/preview/project-management-members/", project_management_members),
    path("api/preview/bindings/", bindings),
    path("api/preview/roster/", roster),
    path("api/preview/roster/filter-options/", roster_filter_options),
    path("api/preview/employees/", employees),
    path("api/preview/employments/<int:employment_id>/transfer/", transfer),
    path("api/preview/employments/<int:employment_id>/leave/", leave),
    path("api/preview/former-employments/", former_employments),
    path("api/preview/employees/<int:employee_id>/rehire/", rehire),
]
