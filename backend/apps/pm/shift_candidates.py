"""按计划全时段解析项目直播间中的可见排班成员。"""
from collections import Counter

from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.hr.models import Assignment
from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id
from apps.rbac.models import GrantField
from apps.rbac.services.policy import PolicyDenied
from .models import ConfirmationStatus, ProjectMember
from .services.operations import _decimal
from .services.schedule_staffing import StaffingScope, check_staffing, load_staffing_sources
from .services.scheduling import _period
from .workbench_params import day, instant, room_link


PERSON_FIELDS = {"host_id": "HOST", "second_host_id": "HOST", "control_id": "CONTROL"}


class OptionsPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_room_id", "business_date",
                            "planned_start_at", "planned_end_at", "field")


def require_staff_fields(policy):
    """选人、提交及回读使用同一组授权的来源字段。"""
    policy.require_query_fields("pm.member", "view", ("project_room_id", "role_code", "employee_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project", "view", ("starts_on", "ends_on"))
    policy.require_query_fields("hr.employee", "view", ("employee_id", "hired_on", "left_on"))


def covered_staff(policy, room, start, end, *, role, employee_id=None):
    """返回覆盖全时段的可读任职。跨午夜调岗须对涉及的每段任职都有员工编号读取权。"""
    window = StaffingScope(room.pk, start, end, [])
    first, last = window.days()
    assignments = policy.scope("hr.employee", "view").filter(Assignment.objects.select_related("employment__employee"))
    members = ProjectMember.objects.filter(
        project=room.project, project_room=room, role_code=role, status_code=ConfirmationStatus.CONFIRMED,
        valid_from__lte=first, employee_id__in=assignments.order_by().values("employment__employee_id"),
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=last))
    if employee_id is not None:
        members = members.filter(employee_id=employee_id)
    visible = policy.scope("pm.member", "view").filter(members)
    links = list(visible.order_by("employee_id", "pk").values_list("employee_id", "pk"))
    counts = Counter(person for person, _ in links)
    # 创建服务按员工及岗位匹配唯一关系，有歧义的记录先在人员档案中更正。
    window.rows.extend({"employee_id": person, "member_id": link_id, "role_code": role}
                       for person, link_id in links if counts[person] == 1)
    if not window.rows:
        return []
    review = check_staffing(window, None, set(), load_staffing_sources([window]))
    # check_staffing 对有完整覆盖的任用返回来源，对缺日或重叠者返回 issues。
    participants = review["participants"]
    source_ids = {slot["assignment_id"] for person in participants for slot in person.get("assignments", [person])}
    allowed = {row.pk: row for row in assignments.filter(pk__in=source_ids)
               if policy.read_fields("hr.employee", "view", row).get("employee_id") == GrantField.ReadState.PLAIN}
    return [allowed[person["assignment_id"]] for person in participants
            if all(slot["assignment_id"] in allowed for slot in person.get("assignments", [person]))]


def planned_people(policy, room, start, end, data):
    """把表单中的人员和百分数交给排班服务，实际业绩仍由实播归因登记。"""
    require_staff_fields(policy)
    people = []
    if "second_host_share_percent" in data and "second_host_id" not in data:
        raise ValidationError("请先选择第二名主播。")
    if "second_host_id" in data and not {"host_share_percent", "second_host_share_percent"} <= data.keys():
        raise ValidationError("双主播均须填写计划份额。")
    shares = {"host_id": "host_share_percent", "second_host_id": "second_host_share_percent"}
    for field, role in PERSON_FIELDS.items():
        if field not in data:
            continue
        employee_id = positive_id(data[field])
        if not covered_staff(policy, room, start, end, role=role, employee_id=employee_id):
            raise PolicyDenied()
        person = {"employee_id": employee_id, "role_code": role, "display_order": len(people)}
        share_key = shares.get(field)
        if share_key and share_key in data:
            percent = _decimal(data[share_key], share_key, 9, 6)
            if percent is None or not 10 <= percent <= 100:
                raise ValidationError("主播计划份额须在 10% 至 100% 之间。")
            person["performance_share"] = percent / 100
        people.append(person)
    return people


def shift_crew_detail(policy, shift):
    """只展示班次字段及相应历史任职均允许查看的人员，避免通过排班读取受限花名册。"""
    states = policy.read_fields("pm.shift", "view", shift)
    rows = list(shift.participants.filter(role_code__in=("HOST", "CONTROL")).order_by("display_order", "pk"))
    allowed = {}
    try:
        policy.require_object("pm.project_room", "view", shift.project_room)
        policy.require_object("pm.project", "view", shift.project_room.project)
        require_staff_fields(policy)
        for role in {p.role_code for p in rows}:
            staff = covered_staff(policy, shift.project_room, shift.planned_start_at, shift.planned_end_at, role=role)
            allowed[role] = {a.employment.employee_id: a for a in staff}
    except PolicyDenied:
        return []
    output = []
    host_number = 0
    for person in rows:
        field, share_field = "control_id", None
        if person.role_code == "HOST":
            host_number += 1
            field, share_field = (("host_id", "host_share_percent") if host_number == 1
                                  else ("second_host_id", "second_host_share_percent"))
        job = allowed[person.role_code].get(person.employee_id)
        if job is None or states.get(field) != GrantField.ReadState.PLAIN:
            continue
        name = policy.project("hr.employee", "view", job, {"full_name": job.employment.employee.full_name})
        values = {field: person.employee_id}
        if share_field and person.performance_share is not None:
            values[share_field] = format((person.performance_share * 100).normalize(), "f")
        output.append({**policy.project("pm.shift", "view", shift, values), **name})
    return output


class ShiftHostOptions(ResourceAPIView):
    """只向本房间可创建班次的经办人分页返回匹配主播；提交时重新核实。"""
    resource_code = "pm.shift"
    action_map = {"get": "create"}

    def get(self, request):
        params = request.query_params
        validate_query(request, OptionsPage.allowed_query_params)
        raw = params.get("project_room_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请选择项目直播间。")
        room = room_link(self.policy, int(raw))
        field = params.get("field", "host_id")
        if field not in PERSON_FIELDS:
            raise ValidationError("请选择排班人员类型。")
        check_target(self.policy, self.resource_code, room.project.department_id, {field: None, "project_room_id": None})
        require_staff_fields(self.policy)
        start, end = instant(params.get("planned_start_at")), instant(params.get("planned_end_at"))
        _period(room, day(params.get("business_date")), start, end)
        rows = covered_staff(self.policy, room, start, end, role=PERSON_FIELDS[field])
        pagination = OptionsPage()
        page = pagination.paginate_queryset(rows, request)
        items = [self.policy.project("hr.employee", "view", row, {"employee_id": row.employment.employee_id,
            "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no}) for row in page]
        return pagination.get_paginated_response(items)
