"""新建排班时按创建权选择项目，再读取该项目已确认的直播间关联。"""
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from .declaration import SHIFT_REQUIRED
from .models import ConfirmationStatus, Project, ProjectRoom
from .schedule_release_api import can_read_room_name


def writable_projects(policy):
    """项目所在部门须能填写全部排班必填项。项目和直播间仍分别核对查看权限。"""
    departments = policy.departments_with_access("pm.shift", "create", writable_fields=SHIFT_REQUIRED)
    return Project.objects.filter(department_id__in=departments)


class ShiftProjectOptions(ResourceAPIView):
    resource_code = "pm.shift"
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        rows = self.policy.scope("pm.project", "view").filter(writable_projects(self.policy)).order_by("pk")
        paginator = APIPagination()
        page = paginator.paginate_queryset(rows, request)
        response = paginator.get_paginated_response([self.policy.project("pm.project", "view", row, {
            "id":row.pk, "name":row.name, "project_code":row.project_code}) for row in page])
        response["Cache-Control"] = "private, no-store"
        return response


class ShiftRoomOptions(ResourceAPIView):
    resource_code = "pm.shift"
    action_map = {"get": "create"}

    @projected_list
    def get(self, request, project_id):
        project = related(self.policy, "pm.project", writable_projects(self.policy), pk=positive_id(project_id))
        self.policy.require_query_fields("pm.project_room", "view", ("project_id",))
        rows = self.policy.scope("pm.project_room", "view").filter(ProjectRoom.objects.filter(
            project=project, status_code=ConfirmationStatus.CONFIRMED)).select_related("project", "room").order_by("pk")
        paginator = APIPagination()
        items = []
        for link in paginator.paginate_queryset(rows, request):
            item = self.policy.project("pm.project_room", "view", link, {
                "id":link.pk, "room_id":link.room_id, "valid_from":link.valid_from, "valid_to":link.valid_to})
            if can_read_room_name(self.policy, link):
                item["room_name"] = link.room.name
            items.append(item)
        response = paginator.get_paginated_response(items)
        response["Cache-Control"] = "private, no-store"
        return response
