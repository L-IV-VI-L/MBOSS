"""按计划全时段解析项目直播间中的可见排班成员。"""
from collections import Counter

from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.hr.models import Assignment
from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target
from apps.rbac.models import GrantField
from .models import ConfirmationStatus, ProjectMember
from .services.schedule_staffing import StaffingScope, check_staffing, load_staffing_sources
from .services.scheduling import _period
from .workbench_params import day, instant, room_link


class OptionsPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_room_id", "business_date", "planned_start_at", "planned_end_at")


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
        check_target(self.policy, self.resource_code, room.project.department_id, {"host_id": None, "project_room_id": None})
        self.policy.require_query_fields("pm.member", "view", ("project_room_id", "role_code", "employee_id", "valid_from", "valid_to"))
        self.policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "valid_from", "valid_to"))
        self.policy.require_query_fields("pm.project", "view", ("starts_on", "ends_on"))
        self.policy.require_query_fields("hr.employee", "view", ("employee_id", "hired_on", "left_on"))
        start, end = instant(params.get("planned_start_at")), instant(params.get("planned_end_at"))
        _period(room, day(params.get("business_date")), start, end)
        rows = covered_staff(self.policy, room, start, end, role="HOST")
        pagination = OptionsPage()
        page = pagination.paginate_queryset(rows, request)
        items = [self.policy.project("hr.employee", "view", row, {"employee_id": row.employment.employee_id,
            "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no}) for row in page]
        return pagination.get_paginated_response(items)
