"""工资标准以任职部门为授权对象。金额明细和写操作仅授予受保护角色。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import Assignment

RESOURCE = "hr.wage_standard"
_spec = form_resource("wage_standard", "个人工资标准", Assignment, "/hr/employees",
    {"id": "任职编号", "standard": "工资标准及分项金额"}, department_path="department_id",
    writable=("standard",), extra_actions=(ActionSpec("confirm", "确认工资标准", is_sensitive=True,
        state_rule="符合现行工资构成和区间规则的草稿可确认，已确认版本重复请求返回同一结果。"),))
WAGES = replace(_spec, menus=(), actions=tuple(replace(a, is_sensitive=True) for a in _spec.actions),
                fields=tuple(replace(f, is_sensitive=True) if f.key == "standard" else f for f in _spec.fields))
