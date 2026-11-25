"""HR 方案库使用独立授权，项目选择按项目所属部门控制。"""

from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from .models import CommissionScheme, ProjectSchemeOption

SCHEME = "hr.commission_scheme"
BIND = "hr.scheme_choice"
CONFIG = ("plan_name", "basis", "rule", "manual_adjustment")
BIND_FIELDS = ("scheme_id", "project_id", "audience", "employee_id")

SCHEME_RESOURCE = form_resource(
    "commission_scheme",
    "绩效方案",
    CommissionScheme,
    "/hr/performance-schemes",
    {
        "id": "方案编号",
        "plan_name": "方案名称",
        "basis": "计算方式",
        "rule": "佣金规则",
        "manual_adjustment": "允许手工调整",
    },
    writable=CONFIG,
    masked=("rule",),
)
# 选择器嵌入项目详情，不注册另一个业务菜单。
CHOICE_RESOURCE = replace(
    form_resource(
        "scheme_choice",
        "选择项目人员绩效方案",
        ProjectSchemeOption,
        "/pm/projects",
        {
            "id": "关联编号",
            "scheme_id": "方案编号",
            "project_id": "项目",
            "audience": "适用范围",
            "employee_id": "员工",
        },
        department_path="project.department_id",
        writable=BIND_FIELDS,
    ),
    menus=(),
)
