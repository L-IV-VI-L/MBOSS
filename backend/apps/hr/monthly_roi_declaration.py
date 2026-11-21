"""个人月绩效工作台的资源与敏感字段声明。"""

from dataclasses import replace
from django.db.models import Q

from apps.pm.models import ProjectMember
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, Ownership


RESOURCE = "hr.monthly_roi"
REQUIRED = ("period_month", "employment_id", "member_plan_id", "version")
COMMANDS = {"confirm": (REQUIRED, ("reason",))}
FIELDS = {
    "id": "成员编号", "employee_name": "员工", "room_name": "直播间", "role_name": "角色",
    "period_month": "业务月", "employment_id": "任用", "member_plan_id": "方案绑定", "choices": "任用和方案选项",
    "evidence": "实际参与段与归因版本", "history": "已采用的来源版本", "status": "范围核对结论",
    "plan_inputs": "方案其他指标金额、比率与来源版本",
    "personal_gsv": "个人 GSV", "personal_ad_spend": "个人消耗", "roi": "个人月 ROI",
    "version": "核对版本", "reason": "更正原因",
}
_spec = form_resource(
    "monthly_roi", "整月绩效核对", ProjectMember, "/hr/monthly-roi", FIELDS,
    department_path="project.department_id", masked=("employee_name", "personal_gsv", "personal_ad_spend", "roi"),
    extra_actions=(ActionSpec("confirm", "确认或更正整月绩效", allows_write=True, is_sensitive=True,
                              state_rule="归因完整且消耗大于零，重新核实任用、方案、来源版本"),),
)
# 本人数据以员工显式绑定的账号归属，部门经办仍按项目部门筛选同一资源。
MONTHLY_ROI = replace(
    _spec, scopes=_spec.scopes | {"SELF"}, adapter=replace(
        _spec.adapter, object_context=lambda row: Ownership(department_id=row.project.department_id, owner_user_id=row.employee.account_id),
        owner_filter=lambda user_id: Q(employee__account_id=user_id),
    ),
    fields=tuple(replace(
        f, is_sensitive=f.key in {"personal_gsv", "personal_ad_spend", "roi", "evidence", "history", "status", "plan_inputs"},
        writable=f.key in (*REQUIRED, "reason"),
    ) for f in _spec.fields),
)
