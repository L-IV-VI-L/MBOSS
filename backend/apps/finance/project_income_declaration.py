"""FIN-02 按月末项目版本授予只读台账权限，金额和原单依据独立裁剪。"""
from dataclasses import replace
from apps.pm.models import ProjectVersion
from apps.rbac.services.business_resources import form_resource
from .income_declaration import with_list_menu

RESOURCE = "finance.project_income"
LABELS = {
    "id": "项目记录编号", "period_month": "业务月份", "department_name": "所属部门",
    "project_name": "项目名称", "project_code": "项目编号", "planned_gsv": "规划 GSV", "actual_gsv": "实际 GSV",
    "planned_settlement": "规划结款", "actual_settlement": "实际结款", "penalty_amount": "当月扣罚",
    "recognized_income": "确认收入", "income_status": "收入状态", "received_amount": "截至日已收（累计净核销）",
    "remaining_amount": "截至日剩余应收", "payment_status": "回款情况", "evidence": "采用的原始依据",
    "invoice_status": "结算业务月开票状态", "effective_invoice_amount": "关联结算有效开票净额",
    "remaining_invoice_amount": "剩余应开金额", "independent_invoice_amount": "独立开票净额",
    "ad_spend_amount": "千川费用（已确认的项目原单）",
    "operating_income_amount": "本月最终结款收入",
}
AMOUNTS = ("planned_gsv", "actual_gsv", "planned_settlement", "actual_settlement", "penalty_amount",
           "recognized_income", "received_amount", "remaining_amount", "effective_invoice_amount",
           "remaining_invoice_amount", "independent_invoice_amount", "ad_spend_amount", "operating_income_amount")
_spec = with_list_menu(form_resource("project_income", "项目月收入台账", ProjectVersion, "/finance/project-income",
                                     LABELS, department_path="department_id", masked=AMOUNTS))
# 月度财务输入尚无独立台账，扣罚金额及原始依据只向获准受保护字段的角色开放。
PROJECT_INCOME = replace(_spec, fields=tuple(
    replace(field, is_sensitive=True) if field.key in {"penalty_amount", "evidence"} else field for field in _spec.fields
))
