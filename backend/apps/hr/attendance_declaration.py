"""月出勤工作台按每一版记录的历史部门授权。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .attendance_models import AttendanceMonth


RESOURCE = "hr.attendance_month"
REQUIRED = ("unit_code", "required_units", "source_reference")
OPTIONAL = ("credited_units", "rest_units")
CREATE = ("assignment_id", "period_month", *REQUIRED, *OPTIONAL)
COMMANDS = {"confirm": ((), ()), "revise": ((*REQUIRED, "adjustment_reason"), OPTIONAL)}
SENSITIVE = {"employee_name", "employee_no", "credited_units", "rest_units", "source_reference", "adjustment_reason", "feishu_evidence"}

_spec = form_resource("attendance_month", "月度出勤", AttendanceMonth, "/hr/attendance-months", {
    "id": "出勤编号", "assignment_id": "任职", "employee_name": "员工姓名", "employee_no": "工号",
    "period_month": "所属月份", "unit_code": "出勤单位", "required_units": "应出勤",
    "credited_units": "实际计薪出勤", "rest_units": "休息单位", "source_reference": "出勤依据",
    "revision_no": "版本", "supersedes_id": "前版编号", "adjustment_reason": "更正依据", "status_code": "状态",
    "feishu_evidence": "飞书逐日打卡依据",
}, department_path="department_id", writable=CREATE, masked=SENSITIVE, extra_actions=(
    ActionSpec("confirm", "确认出勤", allows_write=True, is_sensitive=True, state_rule="资料完整且来源仍有效"),
    ActionSpec("revise", "补录或更正出勤", allows_write=True, is_sensitive=True, state_rule="引用前版和更正依据，保留历史"),
    ActionSpec("sync_feishu", "核对飞书打卡", is_sensitive=True, state_rule="按获授权任用读取，登记另验创建或更正权"),
))
ATTENDANCE = replace(_spec, actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a for a in _spec.actions),
                     fields=tuple(replace(f, is_sensitive=f.key in SENSITIVE, writable=f.key in (*CREATE, "adjustment_reason"))
                                  for f in _spec.fields))
