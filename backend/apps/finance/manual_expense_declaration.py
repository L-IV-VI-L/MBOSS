"""手录费用资源。归属范围采用原单登记的部门，公司和待核归属记录要求全范围。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .income_declaration import with_list_menu
from .manual_expense_models import ManualExpense


RESOURCE = "finance.manual_expense"
ORIGIN = ("entity_name", "voucher_no", "voucher_line")
FACTS = ("period_month", "expense_subject", "amount", "bearer_code", "source_reference")
TARGETS = ("project_id", "department_id", "project_detail", "rent_rooms")
CREATE = (*ORIGIN, *FACTS)
REVISE = (*FACTS, "correction_reason")
FIELDS = {
    "id":"补录编号", "entity_name":"凭据主体", "voucher_no":"凭据号", "voucher_line":"凭据行号",
    "period_month":"费用所属月", "expense_subject":"费用科目", "amount":"金额（元）", "bearer_code":"费用归属",
    "project_id":"项目", "department_id":"部门", "source_reference":"费用说明及依据", "revision_no":"版本",
    "supersedes_id":"上一版编号", "correction_reason":"更正原因", "status_code":"确认状态",
    "department_name":"承担部门", "project_name":"承担项目",
    "project_detail":"项目费用明细",
    "rent_rooms":"房号、项目及租金分摊",
    "reimbursement_payment_id":"对应报销实付",
    "operating_mapping":"手录科目的报表归类",
}
MANUAL_EXPENSE = with_list_menu(form_resource(
    "manual_expense", "经营费用补录", ManualExpense, "/finance/manual-expenses", FIELDS,
    department_path="department_id", writable=(*CREATE,*TARGETS,"correction_reason","reimbursement_payment_id"), masked=("amount","source_reference"),
    extra_actions=(ActionSpec("confirm","确认原单",state_rule="核对凭据和最新草稿"),
                   ActionSpec("void_draft","撤销费用草稿",allows_write=True,state_rule="仅限未确认且未关联实付的最新草稿"),
                   ActionSpec("revise","更正原单",allows_write=True,state_rule="保留原版并登记更正依据")),
))
