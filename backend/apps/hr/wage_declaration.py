"""工资标准以任职部门为授权对象。金额明细和写操作仅授予受保护角色。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import Assignment

RESOURCE = "hr.wage_standard"
_spec = form_resource("wage_standard", "个人工资标准", Assignment, "/hr/wage-settings",
    {"id": "任职编号", "standard": "工资标准及分项金额"}, department_path="department_id",
    writable=("standard",), extra_actions=(
        ActionSpec("confirm", "确认工资标准", is_sensitive=True, state_rule="符合现行规则的工资草稿可确认。"),
        ActionSpec("import", "批量导入工资标准", is_sensitive=True, allows_write=True, state_rule="预检通过后登记完整工资草稿。"),
    ))
WAGES = replace(_spec, menus=(replace(_spec.menus[0], name="薪资设置"),), actions=tuple(replace(a, is_sensitive=True) for a in _spec.actions),
                fields=tuple(replace(f, is_sensitive=True) if f.key == "standard" else f for f in _spec.fields))

# 单人登记与批量导入分别授权，均需保护账单金额。
SOCIAL_RESOURCE = "hr.social_bill"
_social = form_resource("social_bill", "个人社保账单", Assignment, "/hr/employees",
    {"id": "任职编号", "bill": "社保基数、分项和账单依据"}, department_path="department_id", writable=("bill",),
    extra_actions=(
        ActionSpec("import", "批量导入社保账单", is_sensitive=True, allows_write=True, state_rule="预检通过且具备当月部门范围。"),
        ActionSpec("confirm", "确认社保账单", is_sensitive=True, state_rule="依据及合计齐全的当前版本可确认。"),
    ))
SOCIAL = replace(_social, menus=(), actions=tuple(replace(a, is_sensitive=True) for a in _social.actions),
                 fields=tuple(replace(f, is_sensitive=True) if f.key == "bill" else f for f in _social.fields))
