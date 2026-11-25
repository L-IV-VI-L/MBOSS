"""工作台九项标准使用固定计算口径，沿用工资核算的金额密文和版本服务。"""
from django.core.exceptions import ValidationError

from .payroll_inputs import record_wage_standard

ITEMS = {
    "BASIC": ("基本工资", "PRORATE"), "POSITION": ("岗位工资", "PRORATE"), "ASSESSMENT": ("考核工资", "PRORATE"),
    "TRANSPORT": ("交通补贴", "NOT_PRORATE"), "MEAL": ("餐费补贴", "NOT_PRORATE"),
    "EDUCATION": ("学历补贴", "NOT_PRORATE"), "COMMUNICATION": ("通信补贴", "NOT_PRORATE"),
    "CONFIDENTIALITY": ("保密补贴", "NOT_PRORATE"), "OTHER_ALLOWANCE": ("其他补贴", "NOT_PRORATE"),
}


def matches_entry_rules(standard):
    """历史草稿也可在工作台确认，但须符合九项薪资构成已定的出勤口径。"""
    rules = {name: policy for name, policy in ITEMS.values()}
    rules["底薪"] = "PRORATE"
    items = list(standard.items.all())
    return bool(items) and all(
        (ITEMS[item.item_code][1] if item.item_code in ITEMS else rules.get(item.item_name_snapshot)) == item.attendance_policy_code
        for item in items)


def save_wage_entry(job, *, amounts, start, end, predecessor, reason, key, actor_id):
    """每次提交完整标准。空白项不参与，明确录入的零金额保留。"""
    if not isinstance(amounts, dict) or not amounts or amounts.keys() - ITEMS.keys():
        raise ValidationError("请选择工资项目并填写金额。")
    items = [{"item_code": code, "item_name_snapshot": name, "attendance_policy_code": policy,
              "display_order": index, "amount": amounts[code]}
             for index, (code, (name, policy)) in enumerate(ITEMS.items(), 1) if code in amounts]
    return record_wage_standard(employee_id=job.employee_id, employment_id=job.pk, valid_from=start, valid_to=end,
        items=items, source_system_code="HR_WORKBENCH", source_record_key=key, source_version_key="1",
        supersedes_id=predecessor, change_reason=reason, actor_id=actor_id, check_windows_on_create=True)
