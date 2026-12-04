"""月结准备以经营月有效的项目版本部门作为归属，支持按字段预览和逐项核对。"""
from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import ProjectVersion


CLOSE_REQUIRED = ("period_month", "source_digest", "cost_scope", "sales_treatment")
CLOSE_OPTIONAL = ("business_expense_ids", "management_expense_ids", "sales_expense_ids", "base_result_id", "change_reason")
COST_ENTRY = ("period_month", "base_cost", "expense_percent", "cost_reference", "finance_version")
CLOSE_FIELDS = {
    "id":"项目版本编号", "project_name":"项目", "period_month":"所属月份", "source_digest":"核对版本",
    "income_basis":"当月确认结算", "labor_basis":"有效人工分摊", "expense_basis":"当月项目费用来源",
    "source_issue":"待处理项", "cost_scope":"成本范围核对", "sales_treatment":"销售费用处理",
    "business_expense_ids":"主营费用来源编号", "management_expense_ids":"管理费用来源编号", "sales_expense_ids":"销售费用来源编号",
    "base_result_id":"前版月结编号", "change_reason":"更正说明",
    "base_cost":"月度基础成本", "expense_percent":"GSV 支出比例（%）", "cost_reference":"主营成本登记依据",
    "finance_version":"月度财务版本",
}
_base = form_resource("close_review", "项目月结核对", ProjectVersion, "/pm/close-reviews", CLOSE_FIELDS,
                      department_path="department_id", masked=("income_basis", "expense_basis", "labor_basis", "base_cost", "cost_reference"),
                      extra_actions=(ActionSpec("close_month","确认项目月结",allows_write=True,is_sensitive=True,
                                                state_rule="当前全部来源及分类和范围已经核对，来源版本重查通过"),
                                     ActionSpec("register_cost","登记主营成本",allows_write=True,is_sensitive=True,
                                                state_rule="本月有效项目版本，月度财务输入版本一致且无待处理草稿")))
CLOSE = replace(_base, fields=tuple(replace(f, writable=f.key in (*CLOSE_REQUIRED, *CLOSE_OPTIONAL, *COST_ENTRY),
                                           is_sensitive=f.key in {"income_basis","labor_basis","expense_basis","base_cost","cost_reference"})
                                    for f in _base.fields))
