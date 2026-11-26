"""按排班业务日、项目、计划参与人及状态查询，先限定可见来源再分页。"""
import re
from itertools import groupby

from django.core.exceptions import ValidationError
from apps.hr.models import Assignment
from apps.infra.api.pagination import APIPagination
from apps.rbac.services.policy import PolicyDenied
from .models import Project, ProjectRoom, Shift, ShiftParticipant
from .services.schedule_staffing import StaffingScope
from .shift_candidates import PERSON_FIELDS, covered_staff, require_staff_fields
from .workbench_params import day


FILTERS = ("project_name", "business_date", "end_date", "employee_name", "status_code")


class ShiftPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, *FILTERS)


def shift_filters(policy):
    requirements = {
        "business_date": {"pm.shift": ("business_date",)},
        "status_code": {"pm.shift": ("status_code",)},
        "project_name": {"pm.shift": ("project_room_id",), "pm.project_room": ("project_id",), "pm.project": ("name",)},
        "employee_name": {"pm.shift": ("project_room_id", "planned_start_at", "planned_end_at", *PERSON_FIELDS),
                          "hr.employee": ("full_name",)},
    }
    available = []
    for key, fields in requirements.items():
        try:
            for resource, keys in fields.items():
                policy.require_query_fields(resource, "view", keys)
            if key == "employee_name":
                require_staff_fields(policy)
        except PolicyDenied:
            continue
        available.append(key)
    if "business_date" in available:
        available.append("end_date")
    return available


def visible_rooms(policy, project_name=None):
    projects = policy.scope("pm.project", "view").filter(Project.objects.all())
    if project_name is not None:
        projects = projects.filter(name__icontains=project_name)
    rooms = ProjectRoom.objects.select_related("project").filter(project_id__in=projects.order_by().values("pk"))
    return policy.scope("pm.project_room", "view").filter(rooms)


def matching_shifts(policy, rows, name):
    jobs = policy.scope("hr.employee", "view").filter(Assignment.objects.filter(employment__employee__full_name__icontains=name))
    people = ShiftParticipant.objects.filter(
        shift_id__in=rows.order_by().values("pk"), role_code__in=("HOST", "CONTROL"),
        employee_id__in=jobs.order_by().values("employment__employee_id"),
    ).select_related("shift__project_room__project").order_by(
        "shift__project_room_id", "role_code", "shift__planned_start_at", "shift__planned_end_at", "pk",
    )

    def window(person):
        shift = person.shift
        days = StaffingScope(shift.project_room_id, shift.planned_start_at, shift.planned_end_at, []).days()
        return shift.project_room_id, person.role_code, days

    # 同房间、角色、覆盖日期复用一次历史任职核对；双主播同名也只计一个班次。
    matches = set()
    for _, candidates in groupby(people.iterator(chunk_size=256), key=window):
        eligible = None
        for person in candidates:
            if eligible is None:
                shift = person.shift
                jobs = covered_staff(policy, shift.project_room, shift.planned_start_at, shift.planned_end_at,
                                     role=person.role_code)
                eligible = {job.employment.employee_id for job in jobs}
            if person.employee_id in eligible:
                matches.add(person.shift_id)
    return rows.filter(pk__in=matches)


def filter_shifts(policy, rows, params, permitted):
    if (set(FILTERS) & params.keys()) - set(permitted):
        raise PolicyDenied("field")
    dates = {}
    for key in ("business_date", "end_date"):
        if key in params:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", params[key]):
                raise ValidationError("请选择有效的业务日期。")
            dates[key] = day(params[key])
    if "end_date" in dates and ("business_date" not in dates or dates["end_date"] < dates["business_date"]):
        raise ValidationError("请先选择业务日期，结束日期须在该日或之后。")
    if "business_date" in dates:
        start = dates["business_date"]
        rows = rows.filter(business_date__range=(start, dates.get("end_date", start)))
    if "status_code" in params:
        if params["status_code"] not in Shift.Status.values:
            raise ValidationError("请选择有效的排班状态。")
        rows = rows.filter(status_code=params["status_code"])
    names = {}
    for key, limit in (("project_name", 128), ("employee_name", 64)):
        if key in params:
            names[key] = params[key].strip()
            if not 1 <= len(names[key]) <= limit:
                raise ValidationError("请填写有效的项目名称或人员姓名。")
    if names:
        rooms = visible_rooms(policy, names.get("project_name"))
        rows = rows.filter(project_room_id__in=rooms.order_by().values("pk"))
    if "employee_name" in names:
        rows = policy.scope("pm.shift", "view").filter(rows)
        return matching_shifts(policy, rows, names["employee_name"])
    return rows
