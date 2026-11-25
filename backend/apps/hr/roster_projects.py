"""正式花名册按任用期间查询允许查看的项目经历，范围裁剪先于计数和分页。"""
from datetime import timedelta

from django.db.models import F, Q, Value
from django.db.models.functions import Coalesce, Greatest
from apps.infra.api.pagination import APIPagination
from apps.pm.models import ConfirmationStatus, LiveRoom, Project, ProjectMember, ProjectRoom
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .workbench_actions import roster_rows


def require_project_fields(policy):
    """项目及成员日期参与筛选，须在查询范围内获明文授权。"""
    policy.require_query_fields("pm.project", "view", ("id", "name", "starts_on", "ends_on", "status_code"))
    policy.require_query_fields("pm.member", "view", ("project_id", "project_room_id", "employee_id", "role_code", "valid_from", "valid_to"))


def visible_members(policy, rows):
    """房间参与须能读房间关联，建档负责人和主播还受项目名单字段约束。"""
    project_ids = policy.scope("pm.project", "view").filter(Project.objects.all()).values("pk")
    rows = policy.scope("pm.member", "view").filter(rows.filter(project_id__in=project_ids))
    allowed = Q(project_room__isnull=True)
    try:
        policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "valid_from", "valid_to"))
        rooms = policy.scope("pm.project_room", "view").filter(ProjectRoom.objects.filter(status_code=ConfirmationStatus.CONFIRMED))
        allowed |= Q(project_room_id__in=rooms.values("pk"), project_room__project_id=F("project_id"))
    except PolicyDenied:
        pass
    rows = rows.filter(allowed)
    for role, field in (("PROJECT_LEAD", "leader_id"), ("HOST", "host_ids")):
        departments = policy.departments_with_access("pm.project", "view", plain_fields=(field,))
        rows = rows.filter(~Q(project_room__isnull=True, role_code=role) | Q(project__department_id__in=departments))
    return rows


def can_read_projects(policy, assignment):
    """所选任用须能读员工及日期，不通过旧工号读取另一次任用。"""
    fields = policy.read_fields("hr.employee", "view", assignment)
    if any(fields.get(key) != "PLAIN" for key in ("id", "employee_id", "hired_on", "left_on")):
        return False
    try:
        require_project_fields(policy)
    except PolicyDenied:
        return False
    return True


def room_names_for_page(policy, members):
    """房间编号及名称均有对应读取权时才展示名称。"""
    try:
        policy.require_query_fields("pm.project_room", "view", ("room_id",))
        policy.require_query_fields("pm.room", "view", ("id", "name"))
    except PolicyDenied:
        return {}
    ids = {row.project_room.room_id for row in members if row.project_room_id}
    rooms = policy.scope("pm.room", "view").filter(LiveRoom.objects.filter(pk__in=ids))
    return dict(rooms.values_list("id", "name"))


class RosterProjects(ResourceAPIView):
    """按项目、成员、直播间和任用的共同有效期间返回分页经历。"""
    resource_code = "hr.employee"
    action_map = {"get": "view"}

    def get(self, request, pk):
        assignment = related(self.policy, self.resource_code, roster_rows("current") | roster_rows("left"), pk=pk)
        if not can_read_projects(self.policy, assignment):
            raise PolicyDenied("field")
        job = assignment.employment
        members = ProjectMember.objects.filter(employee_id=job.employee_id, status_code=ConfirmationStatus.CONFIRMED)
        members = visible_members(self.policy, members).exclude(project__status_code=Project.Status.ENDED, project__ends_on__isnull=True)
        members = members.annotate(period_start=Greatest(
            "valid_from", "project__starts_on", Value(job.hired_on), Coalesce("project_room__valid_from", "valid_from"),
        )).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=F("period_start")),
            Q(project_room__valid_to__isnull=True) | Q(project_room__valid_to__gt=F("period_start")),
            Q(project__ends_on__isnull=True) | Q(project__ends_on__gte=F("period_start")),
        )
        if job.left_on:
            members = members.filter(period_start__lte=job.left_on)
        members = members.select_related("project", "project_room").order_by("-period_start", "-pk")
        pagination = APIPagination()
        page = pagination.paginate_queryset(members, request)
        room_names = room_names_for_page(self.policy, page)
        items = []
        for row in page:
            # 项目与离职截止日含当日，成员与房间关联的 valid_to 是首个无效日。
            ends = [job.left_on, row.project.ends_on]
            for end in (row.valid_to, row.project_room.valid_to if row.project_room else None):
                if end:
                    ends.append(end - timedelta(days=1))
            items.append({"project_id": row.project_id, "project_name": row.project.name, "role": row.role_name_snapshot or row.role_code,
                          "room_name": room_names.get(row.project_room.room_id) if row.project_room_id else None,
                          "starts_on": row.period_start, "ends_on": min((day for day in ends if day), default=None)})
        return pagination.get_paginated_response(items)
