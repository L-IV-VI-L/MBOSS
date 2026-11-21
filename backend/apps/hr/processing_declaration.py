"""工资经办与人员成本使用独立的金额字段、办理动作和历史部门归属。"""
from dataclasses import replace
from django.db.models import Q
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, Ownership
from .employee_cost_models import EmployeeMonthCost
from .payroll_models import PayrollRecord


def employee_self_scope(resource):
    """本人范围只使用稳定、唯一、显式绑定的登录账号，历史部门范围保持原样。"""
    adapter = replace(resource.adapter,
                      object_context=lambda row: Ownership(department_id=row.department_id, owner_user_id=row.employee.account_id),
                      owner_filter=lambda user_id: Q(employee__account_id=user_id))
    return replace(resource, scopes=resource.scopes | {"SELF"}, adapter=adapter)


RUN_CREATE = ("assignment_id", "period_month", "performance_ids", "adjustment_ids", "performance_merge_basis")
RUN_COMMANDS = {
    "confirm_gross": ((), ()),
    "confirm_net": (("social_input_id", "tax_input_id"), ()),
    "register_tax": (("tax_amount", "source_record_key"), ()),
    "revise": (("change_reason",), ("performance_ids", "adjustment_ids", "performance_merge_basis")),
}
RUN_FIELDS = {
    "id": "编号", "period_month": "工资所属月", "assignment_id": "任职编号", "employee_name": "员工姓名",
    "department_name": "计薪部门", "batch_code": "批次", "batch_revision": "版本",
    "gross_confirmed_at": "应发确认时间", "confirmed_at": "实发确认时间", "gross_amount": "应发金额",
    "net_amount": "实发金额", "status_code": "状态", "attendance_id": "已采用出勤",
    "wage_sources": "工资标准及版本", "performance_ids": "采用绩效编号", "adjustment_ids": "采用调整编号",
    "performance_merge_basis": "绩效合并依据", "social_input_id": "社保版本编号", "tax_input_id": "税额版本编号",
    "tax_amount": "税额", "source_record_key": "税款来源单号", "change_reason": "更正原因",
}
COST_CREATE = ("payroll_record_ids", "social_input_id", "prior_cost_id", "change_reason")
COST_FIELDS = {
    "id": "编号", "period_month": "归属月", "revision_no": "成本版本", "employee_name": "员工姓名",
    "status_code": "状态", "incomplete_reason": "待补原因", "cost_amount": "人员月成本",
    "payroll_record_ids": "确认应发记录编号", "social_input_id": "单位社保版本编号",
    "prior_cost_id": "被更正成本版本编号", "change_reason": "更正原因",
}


def processing_resource(key, name, model, slug, fields, create_fields, commands, sensitive):
    """按已有契约将明文金额与办理动作限制在受保护角色。"""
    actions = tuple(ActionSpec(code, label, allows_write=True, is_sensitive=True, state_rule=state)
                    for code, (label, state) in commands.items())
    spec = form_resource(key, name, model, "/hr/" + slug, fields, department_path="department_id",
                         writable=create_fields, masked=sensitive, extra_actions=actions)
    writable = set(create_fields) | {f for required, optional in RUN_COMMANDS.values() for f in required + optional}
    return replace(spec, actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in spec.actions),
                   fields=tuple(replace(f, is_sensitive=f.key in sensitive, writable=f.key in writable) for f in spec.fields))


RUN = processing_resource("payroll_run", "工资核算", PayrollRecord, "payroll-runs", RUN_FIELDS, RUN_CREATE, {
    "confirm_gross": ("确认应发", "采用当前已核对的试算与来源版本"),
    "register_tax": ("登记税额反馈", "登记与已确认应发指纹匹配的财务原单"),
    "confirm_net": ("确认实发", "核对同员工、本月有效社保及本次应发的税额版本"),
    "revise": ("更正试算", "引用本台创建的前版批次和更正原因，已付工资使用独立补差"),
}, {"employee_name", "gross_amount", "net_amount", "tax_amount", "wage_sources"})
COST = processing_resource("employee_cost", "人员月成本", EmployeeMonthCost, "employee-costs", COST_FIELDS, COST_CREATE, {
    "confirm_cost": ("确认成本", "应发工资与单位社保来源必须完整且有效"),
}, {"employee_name", "cost_amount", "payroll_record_ids", "social_input_id"})
