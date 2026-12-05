"""财务配置的成本归属按提成所属项目授权，金额及人员身份沿用受保护角色的字段规则。"""
from dataclasses import replace

from apps.hr.performance_result_models import PerformanceItem
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .income_declaration import with_list_menu


RESOURCE = "finance.settings"
ACTION = "assign_cost_month"
FIELDS = {"id": "绩效原单", "project_name": "项目", "employee_name": "员工", "amount": "确认提成（元）",
    "performance_month": "业绩月", "confirmation_month": "确认月", "payment_month": "实际发薪月",
    "cost_month": "成本归属月", "revision": "归属版本", "reason": "更正原因", "state": "归属状态",
    "basis_id": "计提依据月结", "history": "归属原单记录"}
WRITE = ("cost_month", "reason")
PRIVATE = {"employee_name", "amount", "history", "reason"}
_spec = form_resource("settings", "财务配置", PerformanceItem, "/finance/settings", FIELDS,
    department_path="member.project.department_id", masked=PRIVATE,
    extra_actions=(ActionSpec(ACTION, "选择成本归属月", allows_write=True, is_sensitive=True,
        state_rule="仅当前确认的项目利润提成可登记。更正须核对已生效归属版本及原因。"),))
SETTINGS = with_list_menu(replace(_spec, fields=tuple(
    replace(f, writable=f.key in WRITE, is_sensitive=f.key in PRIVATE) for f in _spec.fields)))
