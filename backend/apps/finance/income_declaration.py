"""项目收入和月度对账各自声明可读金额与办理权限。"""
from dataclasses import replace
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.historical_ownership import with_frozen_department
from apps.pm.models import Project
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, MenuSpec

SOURCE_FIELDS = ("project_id", "settlement_no", "business_period_month", "settlement_period_month",
                 "settled_at", "recognized_income_amount", "source_reference")
OPTIONAL_SOURCE_FIELDS = ("settlement_amount", "net_settlement_amount")
AMEND_FIELDS = ("business_period_month", "settlement_period_month", "settled_at", "recognized_income_amount",
                "source_reference", "correction_reason")
SOURCE_LABELS = {
    "id": "编号", "project_id": "项目", "settlement_no": "结算单号", "business_period_month": "业务归属月",
    "settlement_period_month": "结算月", "settled_at": "结算时间", "recognized_income_amount": "确认收入",
    "settlement_amount": "实际结款",
    "net_settlement_amount": "原单确认净结款",
    "source_reference": "结算依据", "revision_no": "版本", "supersedes_id": "上一版本", "correction_reason": "更正原因",
    "status_code": "状态",
}
REPORT_LABELS = {
    "id": "项目编号", "project_name": "项目", "period_month": "核对月份", "month_income": "业务月收入",
    "month_invoiced": "本月净开票", "month_cash": "本月到账", "month_applied": "本月净核销", "closing_balance": "月末应收余额",
    "received_unbilled": "已收待开及结算票款明细",
}


def with_list_menu(resource):
    """财务路由沿用现有台账统一的 list 菜单标识。"""
    return replace(resource, menus=(MenuSpec("list", resource.name, path=resource.menus[0].path),))


INCOME = with_list_menu(form_resource(
    "income", "结算收入台账", SettlementFeedback, "/finance/income", SOURCE_LABELS,
    department_path="project.department_id", writable=(*SOURCE_FIELDS, *OPTIONAL_SOURCE_FIELDS, "correction_reason"),
    masked=("recognized_income_amount", "settlement_amount", "net_settlement_amount"),
    extra_actions=(ActionSpec("confirm", "确认收入", state_rule="确认当前结算草稿后计入其业务月"),
                   ActionSpec("void_draft", "撤销结算草稿", allows_write=True, state_rule="仅限最新未确认的结算收入草稿"),
                   ActionSpec("revise", "更正结算", allows_write=True, state_rule="保留原结算并确认新版本")),
))
INCOME = with_frozen_department(INCOME, "confirmed_department_id")
RECONCILIATION = with_list_menu(form_resource(
    "reconciliation", "项目月度对账", Project, "/finance/reconciliation", REPORT_LABELS, department_path="department_id",
    masked=("month_income", "month_invoiced", "month_cash", "month_applied", "closing_balance", "received_unbilled"),
))
