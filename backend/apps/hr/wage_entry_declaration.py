"""工资级手工奖扣独立登记和确认，按登记时计薪任职的部门授权。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .payroll_models import PayrollAdjustment

RESOURCE = "hr.wage_entry"
SOURCE = "HR_WAGE_ENTRY"
CREATE = ("period_month", "assignment_id", "entry_kind", "entry_amount", "source_record_key", "reason")
REVIEW = ("employee_name", "period_month", "entry_kind", "entry_amount", "source_record_key", "reason")
CHANGES = ("entry_kind", "entry_amount", "reason")
COMMANDS = {"confirm": ((), ()), "revise": (CHANGES, ()), "void_draft": (("reason",), ())}
FIELDS = {"id": "奖扣编号", "period_month": "工资所属月", "assignment_id": "计薪任职",
          "employee_name": "姓名", "entry_kind": "奖扣类型", "entry_amount": "奖扣金额",
          "source_record_key": "原单行号", "reason": "奖扣依据", "status_code": "状态", "confirmed_at": "确认时间", "revision_no": "版本", "supersedes_id": "前版编号"}
SENSITIVE = {"entry_amount", "employee_name", "reason", "source_record_key"}
_spec = form_resource("wage_entry", "工资奖扣", PayrollAdjustment, "/hr/wage-entries", FIELDS,
                      department_path="manual_department_id", writable=CREATE, masked=SENSITIVE,
                      extra_actions=(ActionSpec("void_draft", "撤销奖扣草稿", allows_write=True, is_sensitive=True,
                                                state_rule="最新未确认且未被工资采用的手工奖扣"),
                                     ActionSpec("confirm", "确认奖扣", allows_write=True, is_sensitive=True,
                                                state_rule="核对所属员工、月份及奖扣原单"),
                                     ActionSpec("revise", "更正奖扣", allows_write=True, is_sensitive=True,
                                                state_rule="同一原单追加更正版，已确认工资办理补差")))
WAGE_ENTRY = replace(_spec, actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in _spec.actions),
                     fields=tuple(replace(f, is_sensitive=f.key in SENSITIVE) for f in _spec.fields))
