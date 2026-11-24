"""正式直播间方案台账，按项目部门呈现历史绑定并发布新的 ROI 方案。"""
from django.urls import path

from apps.pm.models import Project, ProjectRoom
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.services.policy import PolicyDenied
from .models import RecordStatus
from .roi_plan_declaration import REQUIRED, RESOURCE, TRIAL_FIELDS, WRITE_FIELDS
from .services.roi_plans import PAYOUT_MODE, TEMPLATE, publish_roi_plan, reuse_roi_plan, room_plan_rows
from .workbench_actions import business_date


class RoiPlans(BusinessListView):
    """绑定依现有项目部门裁剪；旧配置只读，单独创建的试算样例逐字段授权。"""
    resource_code = RESOURCE
    writable_fields = WRITE_FIELDS
    required_fields = REQUIRED

    def queryset(self):
        return room_plan_rows()

    def present(self, row):
        snapshot = row.trial_snapshot if isinstance(row.trial_snapshot, dict) else {}
        metric_only = snapshot.get("template") == TEMPLATE
        inputs = snapshot["samples"][0]["inputs"] if metric_only else {}
        values = {
            "id": row.pk, "project_room_id": row.project_room_id, "project_name": row.project_room.project.name,
            "room_name": row.project_room.room.name, "role_code": row.role_code, "plan_name": row.plan.name,
            "plan_version_id": row.plan_version_id, "valid_from": row.valid_from, "valid_to": row.valid_to,
            "status_code": "SUPERSEDED" if row.is_replaced else row.status_code,
            "payout_mode": PAYOUT_MODE if metric_only else None, "sample_gsv": inputs.get("personal_gsv"),
            "sample_spend": inputs.get("personal_ad_spend"), "expected_roi": snapshot.get("expected_roi") if metric_only else None,
        }
        return self.policy.project(RESOURCE, "view", row, values)

    def create(self, context, data):
        rooms = ProjectRoom.objects.filter(status_code=RecordStatus.CONFIRMED).select_related("project")
        room_id = positive_id(data["project_room_id"])
        room = related(context, "pm.project_room", rooms, pk=room_id)
        # 获取项目锁后再复核归属，避免办理使用等待期间已经变更的部门。
        Project.objects.select_for_update().get(pk=room.project_id)
        room = related(context, "pm.project_room", rooms, pk=room_id)
        check_target(context, RESOURCE, room.project.department_id, data)
        data.pop("project_room_id")
        data["valid_from"] = business_date(data["valid_from"])
        data["valid_to"] = business_date(data["valid_to"]) if data.get("valid_to") is not None else None
        return publish_roi_plan(room=room, actor_id=context.current_user().pk, **data)


class ReusePlan(BusinessListView):
    """以原绑定定位获准读取的版本，使用目标部门完整的方案发布授权。"""
    resource_code = RESOURCE
    action_map = {"post": "create"}
    required_fields = ("project_room_id", "role_code", "valid_from")
    writable_fields = (*required_fields, "valid_to")

    def post(self, request, pk):
        """来源主键来自路由，校验、写事务和审计复用台账新增入口。"""
        return super().post(request)

    def create(self, context, data):
        source = related(context, RESOURCE, room_plan_rows().filter(
            status_code=RecordStatus.CONFIRMED, is_replaced=False, plan__is_active=True), pk=self.kwargs["pk"])
        states = context.read_fields(RESOURCE, "view", source)
        copied = ("plan_name", "plan_version_id", "status_code", "payout_mode", *TRIAL_FIELDS)
        if any(states[key] != "PLAIN" for key in copied):
            raise PolicyDenied("field")
        rooms = ProjectRoom.objects.filter(status_code=RecordStatus.CONFIRMED).select_related("project")
        room = related(context, "pm.project_room", rooms, pk=positive_id(data["project_room_id"]))
        Project.objects.select_for_update().get(pk=room.project_id)
        room = related(context, "pm.project_room", rooms, pk=room.pk)
        # 已确认配置的试算和名称也将写入目标绑定，沿用完整发布所需的字段授权。
        check_target(context, RESOURCE, room.project.department_id, dict.fromkeys(set(REQUIRED) | data.keys()))
        return reuse_roi_plan(source=source, room=room, role_code=data["role_code"],
            valid_from=business_date(data["valid_from"]),
            valid_to=business_date(data["valid_to"]) if data.get("valid_to") is not None else None,
            actor_id=context.current_user().pk)


urlpatterns = [path("roi-plans/", RoiPlans.as_view()), path("roi-plans/<int:pk>/bind/", ReusePlan.as_view())]
