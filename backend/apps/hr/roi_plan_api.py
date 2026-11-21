"""正式直播间方案台账，按项目部门呈现历史绑定并发布新的 ROI 方案。"""
from django.db.models import Exists, OuterRef
from django.urls import path

from apps.pm.models import Project, ProjectRoom
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from .models import MemberPlan, RecordStatus
from .roi_plan_declaration import REQUIRED, RESOURCE, WRITE_FIELDS
from .services.roi_plans import PAYOUT_MODE, TEMPLATE, publish_roi_plan
from .workbench_actions import business_date


class RoiPlans(BusinessListView):
    """绑定依现有项目部门裁剪；旧配置只读，单独创建的试算样例逐字段授权。"""
    resource_code = RESOURCE
    writable_fields = WRITE_FIELDS
    required_fields = REQUIRED

    def queryset(self):
        revisions = MemberPlan.objects.filter(supersedes_id=OuterRef("pk"), status_code=RecordStatus.CONFIRMED)
        return MemberPlan.objects.filter(scope_code=MemberPlan.Scope.ROOM).select_related(
            "project_room__project", "project_room__room", "plan",
        ).annotate(is_replaced=Exists(revisions))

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


urlpatterns = [path("roi-plans/", RoiPlans.as_view())]
