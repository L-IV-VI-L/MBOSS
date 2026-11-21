"""适用于直播间实际业务角色的整月 ROI 方案授权。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from .models import MemberPlan


RESOURCE = "hr.roi_plan"
REQUIRED = ("project_room_id", "role_code", "plan_name", "valid_from", "payout_mode",
            "sample_gsv", "sample_spend", "expected_roi")
WRITE_FIELDS = (*REQUIRED, "valid_to")
FIELDS = {
    "id": "方案绑定编号", "project_room_id": "项目直播间绑定", "project_name": "品牌项目",
    "room_name": "直播间", "role_code": "实际业务角色", "plan_name": "方案名称",
    "plan_version_id": "确认的方案版本", "valid_from": "生效日期", "valid_to": "截止日期（不含）",
    "payout_mode": "计薪方式", "sample_gsv": "样例个人 GSV", "sample_spend": "样例个人消耗",
    "expected_roi": "试算预期 ROI", "status_code": "状态",
}
TRIAL_FIELDS = ("sample_gsv", "sample_spend", "expected_roi")
_spec = form_resource("roi_plan", "整月 ROI 方案", MemberPlan, "/hr/roi-plans", FIELDS,
                      department_path="project_room.project.department_id", writable=WRITE_FIELDS, masked=TRIAL_FIELDS)
# 创建会发布可供工资采用的确认版本，委派普通权限不得间接授予这一动作。
ROI_PLAN = replace(
    _spec, actions=tuple(replace(action, is_sensitive=True) if action.key == "create" else action
                         for action in _spec.actions),
    fields=tuple(replace(field, is_sensitive=True) if field.key in TRIAL_FIELDS else field for field in _spec.fields),
)
