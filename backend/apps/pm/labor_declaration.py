"""项目按项目所属部门授权读取人工分摊行，金额、来源在有效角色范围内单独放行。"""
from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from .allocation_models import LaborAllocation

LABOR_WRITE = ("cost_id", "prior_batch_id", "change_reason", "remainder_project_id")
LABOR_FIELDS = {
    "id": "编号", "project_id": "项目", "period_month": "成本归属月", "employee_name": "员工",
    "allocated_amount": "项目承担人工", "numerator": "项目实播秒数", "denominator": "本月实播秒数",
    "cost_id": "人员成本编号", "cost_version": "人员成本版本", "allocation_batch_id": "分摊批次编号",
    "revision_no": "分摊版本", "payroll_versions": "应发工资版本", "social_versions": "单位社保版本",
    "prior_batch_id": "被更正分摊批次", "change_reason": "更正原因", "remainder_project_id": "尾差承担项目",
    "needs_review": "来源待复核",
}
_sensitive = {"allocated_amount", "payroll_versions", "social_versions", "employee_name"}
_base = form_resource("labor_share", "项目人工分摊", LaborAllocation, "/pm/labor-shares", LABOR_FIELDS,
                      department_path="project.department_id", writable=LABOR_WRITE, masked=_sensitive)
LABOR = replace(_base,
                actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in _base.actions),
                fields=tuple(replace(f, is_sensitive=f.key in _sensitive) for f in _base.fields))
