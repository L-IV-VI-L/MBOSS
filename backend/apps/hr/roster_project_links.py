"""从在职任用选择项目，复用项目成员台账及同一套字段授权。"""
from collections import defaultdict
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from apps.hr.models import Employee
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change, record_denial
from apps.pm.declaration import MEMBER_WRITE
from apps.pm.models import ConfirmationStatus, LiveRoom, Project, ProjectRoom
from apps.pm.services.member_limits import MAX_EMPLOYEE_PROJECTS, ProjectLimitReached
from apps.pm.services.operations import ASSIGNABLE_ROOM_ROLES, MANAGEMENT_ROLE_NAMES, record_project_member
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .roster_projects import can_read_projects
from .workbench_actions import roster_rows


BASE_FIELDS = {"employee_id", "role_code", "valid_from"}


def can_link_projects(policy, assignment):
    """按钮要求正在任用、可读项目经历，且有新增成员的必要字段。"""
    if not roster_rows("current").filter(pk=assignment.pk).exists():
        return False
    caps = policy.create_capabilities("pm.member", MEMBER_WRITE)
    fields = set(caps["create_fields"])
    return BASE_FIELDS <= fields and bool(fields & {"project_id", "project_room_id"})


def visible_rooms(policy, today):
    """只提供当前确认且能读取项目、直播间编号和名称的关联。"""
    try:
        policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "room_id", "valid_from", "valid_to"))
        policy.require_query_fields("pm.room", "view", ("id", "name"))
        names = policy.scope("pm.room", "view").filter(LiveRoom.objects.all())
        rooms = policy.scope("pm.project_room", "view").filter(ProjectRoom.objects.all())
    except PolicyDenied:
        return ProjectRoom.objects.none()
    return rooms.filter(status_code=ConfirmationStatus.CONFIRMED, room_id__in=names.values("pk"),
                        valid_from__lte=today).filter(Q(valid_to__gt=today) | Q(valid_to__isnull=True))


class LinkOptions:
    """按当前项目归属取得实际可写字段，先裁剪可选项目再分页。"""

    def __init__(self, policy, assignment, today, ids=None):
        job = assignment.employment
        projects = policy.scope("pm.project", "view").filter(Project.objects.filter(
            status_code=Project.Status.ONGOING, starts_on__lte=today,
        )).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=today))
        if ids is not None:
            projects = projects.filter(pk__in=ids)
        groups = defaultdict(list)
        for dept in projects.order_by().values_list("department_id", flat=True).distinct():
            try:
                target = policy.require_create("pm.member", {"ownership": Ownership(department_id=dept)})
                fields = set(policy.object_write_fields("pm.member", "create", target, MEMBER_WRITE))
            except PolicyDenied:
                continue
            if BASE_FIELDS <= fields:
                for field in fields & {"project_id", "project_room_id"}:
                    groups[field, "valid_to" in fields].append(dept)

        # 有截止日期的关联会写 valid_to，只向可写该字段的经办人提供。
        def eligible(field, prefix=""):
            allowed = Q(**{prefix + "department_id__in": groups[field, True]})
            if not job.left_on:
                allowed |= Q(**{prefix + "department_id__in": groups[field, False], prefix + "ends_on__isnull": True})
            return allowed

        self.management = projects.filter(eligible("project_id"))
        rooms = visible_rooms(policy, today).filter(project_id__in=projects.values("pk")).filter(
            eligible("project_room_id", "project__"),
        ).filter(Q(valid_to__isnull=True) | Q(project__department_id__in=groups["project_room_id", True]))
        self.rooms = rooms.select_related("room").order_by("room__name", "pk")
        self.projects = projects.filter(Q(pk__in=self.management.values("pk")) |
                                        Q(pk__in=rooms.order_by().values("project_id"))).order_by("name", "pk")

    def present(self, page):
        """房间和项目管理两类可选范围分别返回，与写入端使用同一查询。"""
        ids = [p.pk for p in page]
        management = set(self.management.filter(pk__in=ids).values_list("pk", flat=True))
        rooms = defaultdict(list)
        for row in self.rooms.filter(project_id__in=ids):
            rooms[row.project_id].append({"id": row.pk, "name": row.room.name})
        return [{"id": p.pk, "name": p.name, "management": p.pk in management, "rooms": rooms[p.pk]} for p in page]


def submitted_links(data):
    """一次最多选十个不同品牌，每项都须明确选择项目层或直播间角色。"""
    if not isinstance(data, dict) or set(data) != {"links"} or not isinstance(data["links"], list):
        raise ValidationError("请选择项目。")
    links = data["links"]
    if not 1 <= len(links) <= MAX_EMPLOYEE_PROJECTS:
        raise ValidationError("请选择一至十个项目。")
    for item in links:
        if not isinstance(item, dict) or set(item) not in ({"project_id", "role_code"}, {"project_id", "project_room_id", "role_code"}):
            raise ValidationError("项目关联字段无效。")
        positive_id(item["project_id"])
        roles = MANAGEMENT_ROLE_NAMES
        if "project_room_id" in item:
            positive_id(item["project_room_id"])
            roles = ASSIGNABLE_ROOM_ROLES
        if not isinstance(item["role_code"], str) or item["role_code"] not in roles:
            raise ValidationError("请选择该范围的角色。")
    if len({item["project_id"] for item in links}) != len(links):
        raise ValidationError("一次不可重复选择同一品牌。")
    return sorted(links, key=lambda item: item["project_id"])


def current_subject(policy, pk):
    assignment = related(policy, "hr.employee", roster_rows("current"), pk=pk)
    if not can_read_projects(policy, assignment):
        raise PolicyDenied("field")
    return assignment


class RosterProjectLinks(ResourceAPIView):
    """从花名册批量关联项目，仅在事务内重新核实权限和全部来源后保存。"""
    resource_code = "pm.member"
    action_map = {"get": "create", "post": "create"}

    def get(self, request, pk):
        assignment = current_subject(self.policy, pk)
        options = LinkOptions(self.policy, assignment, timezone.localdate())
        pagination = APIPagination()
        page = pagination.paginate_queryset(options.projects, request)
        result = pagination.get_paginated_response(options.present(page))
        result.data.update(management_roles=MANAGEMENT_ROLE_NAMES, room_roles=ASSIGNABLE_ROOM_ROLES)
        return result

    def post(self, request, pk):
        validate_query(request)
        links = submitted_links(request.data)
        try:
            with transaction.atomic(durable=True), control_transaction():
                policy = for_user(request.user)
                policy.require_action("pm.member", "create")
                subject = current_subject(policy, pk)
                ids = [item["project_id"] for item in links]
                visible = policy.scope("pm.project", "view").filter(Project.objects.filter(pk__in=ids))
                # 与项目端统一先锁项目再锁员工，批量操作以主键排序避免交叉等待。
                projects = {p.pk: p for p in visible.select_for_update().order_by("pk")}
                if len(projects) != len(ids):
                    raise PolicyDenied()
                employee = Employee.objects.select_for_update().get(pk=subject.employment.employee_id)
                subject = current_subject(policy, pk)
                if employee.record_state_code != Employee.State.ACTIVE or subject.employment.employee_id != employee.pk:
                    raise PolicyDenied()
                today = timezone.localdate()
                options = LinkOptions(policy, subject, today, ids)
                management = set(options.management.values_list("pk", flat=True))
                rooms = {row.pk: row for row in options.rooms}
                for item in links:
                    project = projects[item["project_id"]]
                    bounds = [d + timedelta(days=1) for d in (project.ends_on, subject.employment.left_on) if d and d < date.max]
                    data = {"employee_id": employee.pk, "role_code": item["role_code"], "valid_from": today}
                    if "project_room_id" in item:
                        room = rooms.get(item["project_room_id"])
                        if room is None or room.project_id != project.pk:
                            raise PolicyDenied()
                        data["project_room_id"] = room.pk
                        if room.valid_to:
                            bounds.append(room.valid_to)
                    elif project.pk in management:
                        data["project_id"] = project.pk
                    else:
                        raise PolicyDenied()
                    if bounds:
                        data["valid_to"] = min(bounds)
                    check_target(policy, self.resource_code, project.department_id, data)
                    data["project_id"] = project.pk
                    row = record_project_member(**data, actor_id=request.user.pk)
                    record_change(actor=request.user, action="policy.write", resource="pm.member.action.create", target=row)
        except ProjectLimitReached:
            record_denial(actor=request.user)
            return Response(status=409)
        return Response(status=204)
