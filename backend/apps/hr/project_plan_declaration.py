"""项目与直播间角色的计薪方案，授权归属均解析到本项目部门。"""

from dataclasses import replace

from django.db.models import Q

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, Ownership

from .models import MemberPlan

RESOURCE = "hr.project_plan"
REQUIRED = ("member_id", "plan_name", "valid_from", "scheme", "sample", "expected")
WRITE = (*REQUIRED, "valid_to")
FIELDS = {
    "id": "绑定编号",
    "member_id": "来源成员",
    "project_id": "项目编号",
    "project_room_id": "项目直播间",
    "role_code": "适用角色",
    "plan_name": "方案名称",
    "valid_from": "生效日",
    "valid_to": "截止日（不含）",
    "scheme": "计薪规则",
    "sample": "试算输入",
    "expected": "样例金额",
    "plan_version_id": "方案版本",
    "month_result": "月度金额及经营依据",
    "period_month": "核算月",
    "settlement_feedback_id": "当月确认结款",
    "salary_employee_ids": "自选项目底薪人员",
    "coverage_note": "整月结款覆盖依据",
    "version": "来源版本",
    "reason": "更正原因",
}
MONTH_FIELDS = ("member_id", "period_month", "settlement_feedback_id", "coverage_note", "version", "reason", "salary_employee_ids")
_spec = form_resource(
    "project_plan",
    "项目角色计薪方案",
    MemberPlan,
    "/hr/project-plans",
    FIELDS,
    department_path="project.department_id",
    writable=(*WRITE, *MONTH_FIELDS),
    masked=("sample", "scheme", "expected", "month_result"),
    extra_actions=(
        ActionSpec(
            "review_month",
            "核对及确认月度角色绩效",
            allows_write=True,
            is_sensitive=True,
            state_rule="有效角色和任用覆盖整月，采用当前确认来源，复核后确认。",
        ),
    ),
)


def department(row):
    project = row.project if row.project_id else row.project_room.project
    return Ownership(department_id=project.department_id)


PROJECT_PLAN = replace(
    _spec,
    ownership_key="hr.member_plan.project_or_room_department.v1",
    adapter=replace(
        _spec.adapter,
        object_context=department,
        department_filter=lambda ids: (
            Q(project__department_id__in=ids) | Q(project_room__project__department_id__in=ids)
        ),
    ),
    actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in _spec.actions),
    fields=tuple(
        replace(f, is_sensitive=True) if f.key in ("sample", "scheme", "expected", "month_result") else f
        for f in _spec.fields
    ),
)
