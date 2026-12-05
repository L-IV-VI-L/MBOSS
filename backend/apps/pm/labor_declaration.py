"""项目按项目所属部门授权读取人工分摊行，金额、来源在有效角色范围内单独放行。"""
from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .allocation_models import LaborAllocation

LABOR_WRITE = ("cost_id", "prior_batch_id", "change_reason", "remainder_project_id")
COUNT_WRITE = ("cost_id", "personnel_group_code", "project_id", "allocated_amount", "change_reason")
MANAGEMENT_WRITE = ("cost_id", "participates", "project_id", "allocated_amount", "allocation_percent", "change_reason")
LABOR_FIELDS = {
    "id": "编号", "project_id": "项目", "period_month": "成本归属月", "employee_name": "员工",
    "department_ids": "经理自选分摊部门", "project_name": "当前项目名称", "personnel_group_code": "分摊人员分类", "method_code": "分摊方式",
    "allocated_amount": "项目承担人工", "numerator": "本项目权重", "denominator": "分摊总权重",
    "cost_id": "人员成本编号", "cost_version": "人员成本版本", "allocation_batch_id": "分摊批次编号",
    "revision_no": "分摊版本", "payroll_versions": "应发工资版本", "social_versions": "单位社保版本",
    "prior_batch_id": "被更正分摊批次", "change_reason": "更正原因", "remainder_project_id": "尾差承担项目",
    "needs_review": "来源待复核",
    "project_commission": "项目工资提成",
    "participates": "管理人员参与分摊", "allocation_percent": "项目分摊百分比",
}
_sensitive = {"allocated_amount", "payroll_versions", "social_versions", "employee_name", "project_commission"}
_base = form_resource("labor_share", "项目人工分摊", LaborAllocation, "/pm/labor-shares", LABOR_FIELDS,
                      department_path="project.department_id", writable=(*LABOR_WRITE, *COUNT_WRITE, *MANAGEMENT_WRITE, "department_ids"), masked=_sensitive,
                      extra_actions=(ActionSpec("count_share", "按项目核对并确认人工分摊", allows_write=True, is_sensitive=True,
                          state_rule="当月人员成本已确认且各项目范围经复核"),
                          ActionSpec("manage_share", "配置并确认管理层人工分摊", allows_write=True, is_sensitive=True,
                                     state_rule="来源为确认的人员月成本，选入项目和原分摊范围须获授权")))
LABOR = replace(_base,
                actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in _base.actions),
                fields=tuple(replace(f, is_sensitive=f.key in _sensitive) for f in _base.fields))
