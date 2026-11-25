"""人事正式工作区共享组织主档，花名册按当期有效任职部门授权。"""

from dataclasses import replace

from apps.org.models import Department
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, ModuleSpec
from .attendance_declaration import ATTENDANCE
from .processing_declaration import COST, RUN, employee_self_scope
from .monthly_roi_declaration import MONTHLY_ROI
from .roi_plan_declaration import ROI_PLAN
from .scheme_declaration import SCHEME_RESOURCE, CHOICE_RESOURCE
from .project_plan_declaration import PROJECT_PLAN
from .models import Assignment, Position
from .payroll_models import PayrollRecord
from .workbench_specs import ACTION_LABELS, CATALOG_ACTIONS, DEPARTMENT_ACTIONS, EMPLOYEE_ACTIONS, PAYROLL_ACTIONS

DEPARTMENT_WRITE = ("code", "name", "parent_id")
POSITION_WRITE = ("department_id", "code", "name")
EMPLOYEE_WRITE = ("full_name", "hired_on", "department_id", "position_id", "employment_type_code", "employee_no")


def commands(specs):
    """动作独立发布，登记补差的授权限定到受保护角色。"""
    conditions = {
        "edit":"仅修改当前有效主档或最近任用的资料", "disable":"当前启用", "enable":"当前停用",
        "delete":"未使用且无业务关联", "reparent":"组织管理员核对父级和组织树无环",
        "transfer":"所选任用有效且目标岗位属于授权部门", "regularize":"试用任用在生效日可转正",
        "leave":"任用尚未办理离职", "rehire":"晚于原有任用离职日", "supplement":"原工资为有效已确认实发版本",
    }
    conditions.update(bind_account="由当前有效超级管理员核对账号绑定", unbind_account="核对原绑定后解除")
    return tuple(ActionSpec(key, ACTION_LABELS[key], allows_write=True, is_sensitive=key in {"supplement", "bind_account", "unbind_account"},
                            state_rule=conditions[key]) for key in specs)

# 已确认工资保存计薪时的任职和部门。授予金额明文须使用受保护角色。
_payroll = form_resource("payroll", "已确认工资", PayrollRecord, "/hr/payroll", {
    "id": "结果编号", "period_month": "工资所属月", "batch_code": "工资批次", "batch_revision": "批次版本",
    "employee_no": "工号", "employee_name": "姓名", "department_name": "计薪部门", "currency_code": "币种",
    "net_amount": "确认实发金额", "confirmed_at": "实发确认时间",
    "business_period_start": "计薪开始日", "business_period_end": "计薪结束日（不含）", "batch_kind_code": "批次类型",
    "payroll_lines": "工资明细及来源", "supplements": "已登记补差", "supplement_month": "补差入账月", "adjustment_amount": "补差金额",
    "reason": "补差依据", "source_record_key": "补差原单号",
}, department_path="department_id", masked=("employee_name", "employee_no", "net_amount"), extra_actions=commands(PAYROLL_ACTIONS))
PAYROLL = replace(_payroll, fields=tuple(
    replace(field, is_sensitive=field.key in {"net_amount", "payroll_lines", "supplements", "adjustment_amount"},
            writable=field.key in PAYROLL_ACTIONS["supplement"][0]) for field in _payroll.fields
))

MODULE = ModuleSpec("hr", "人力资源", (
    form_resource("department", "组织部门", Department, "/hr/departments", {
        "id": "编号", "code": "部门编码", "name": "部门名称", "parent_id": "上级部门", "is_active": "有效",
    }, department_path="pk", writable=DEPARTMENT_WRITE, extra_actions=commands(DEPARTMENT_ACTIONS)),
    form_resource("position", "岗位", Position, "/hr/positions", {
        "id": "编号", "code": "岗位编码", "name": "岗位名称", "department_id": "所属部门", "is_active": "有效",
    }, department_path="department_id", writable=POSITION_WRITE, extra_actions=commands(CATALOG_ACTIONS)),
    form_resource("employee", "员工花名册", Assignment, "/hr/employees", {
        "id": "任职编号", "employee_id": "员工编号", "employee_no": "工号", "full_name": "姓名",
        "hired_on": "入职日期", "department_id": "所属部门", "position_id": "岗位", "position_name": "岗位名称",
        "employment_type_code": "用工类型", "left_on": "最后在职日", "effective_on": "生效日期", "change_reason": "变更原因",
        "account_id":"登录账号", "expected_account_id":"原绑定账号",
    }, department_path="department_id", writable=(*EMPLOYEE_WRITE, "account_id", "expected_account_id", "effective_on", "left_on", "change_reason"),
        extra_actions=commands(EMPLOYEE_ACTIONS), masked=("full_name", "employee_no")),
    ATTENDANCE, ROI_PLAN, MONTHLY_ROI, PROJECT_PLAN, SCHEME_RESOURCE, CHOICE_RESOURCE,
    RUN, COST, employee_self_scope(PAYROLL),
), sort_order=10)
