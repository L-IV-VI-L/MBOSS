"""绩效人工增减使用独立登记和复核权，按原绩效月的任用部门控制。"""
from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .payroll_models import PayrollAdjustment


RESOURCE = "hr.performance_adjustment"
INPUTS = ("result_id", "amount", "reason")
REVIEW_FIELDS = ("employee_name", "business_month", "result_id", "original_amount", "amount", "reason")
FIELDS = {
    "id": "调整单号", "employee_name": "员工", "business_month": "绩效归属月",
    "result_id": "原绩效编号", "result_version": "原绩效版本", "result_kind": "绩效类别",
    "original_amount": "原绩效金额", "amount": "增减金额", "reason": "调整原因", "period_month": "发放月",
    "status_code": "状态", "submitted_by": "登记人", "approved_by": "确认人", "confirmed_at": "确认时间",
    "original_payroll_id": "原工资单号",
}
SENSITIVE = {"employee_name", "amount", "original_amount", "reason"}
_spec = form_resource("performance_adjustment", "手工绩效调整", PayrollAdjustment, "/hr/performance-adjustments",
                      FIELDS, department_path="manual_department_id", writable=INPUTS, masked=SENSITIVE,
                      extra_actions=(ActionSpec("void_draft", "撤销绩效调整草稿", allows_write=True, is_sensitive=True,
                                                state_rule="最新未确认且未被工资采用的手工调整"),
                                     ActionSpec("confirm", "确认调整", allows_write=True, is_sensitive=True,
                                                state_rule="其他有权经办人核对原绩效与调整依据"),))
MANUAL_ADJUSTMENT = replace(_spec, actions=tuple(replace(a, is_sensitive=True) if a.key == "create" else a
                                                 for a in _spec.actions),
                            fields=tuple(replace(f, is_sensitive=f.key in SENSITIVE) for f in _spec.fields))
