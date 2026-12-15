"""统一工作台财务资源，按应收或到账的项目部门、报销单据部门授权。"""

from django.db.models import Q
from apps.finance.models import BankEntry, CompanyOperatingReport, Receivable, Reimbursement
from apps.finance.commands import RULES
from .manual_expense_declaration import MANUAL_EXPENSE
from .expense_mapping_declaration import EXPENSE_MAPPING
from .settings_declaration import SETTINGS
from .invoice_declaration import INVOICE
from .statement_declaration import STATEMENTS
from .income_declaration import INCOME, RECONCILIATION, with_list_menu
from .project_income_declaration import PROJECT_INCOME
from apps.rbac.services.business_resources import form_resource
from apps.pm.models import MonthResult
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.services.declarations import (
    ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec,
)


AR_CREATE = ("project_id", "receivable_no", "amount", "recognized_on", "due_on", "source_record_key")
CASH_CREATE = ("project_id", "financial_record_key", "collection_amount", "business_period_month",
               "settlement_period_month", "occurred_at")
EXPENSE_CREATE = ("company_name", "department_id", "applicant_id", "reimbursement_date", "voucher_no",
                  "attachment_count", "over_budget_reason", "lines")
LINE_KEYS = ("category_code", "subcategory_code", "amount", "project_id", "description", "invoice_count", "remark",
             "month_reimbursement_total", "month_budget", "used_budget")
LABELS = {
    "account_ref": "收款账户", "bank_reference": "银行流水号", "payer": "付款方", "claims": "认领明细",
    "claimed": "已认领金额", "remaining": "待认领金额",
    "project_id": "品牌项目", "receivable_no": "应收单号", "amount": "金额", "balance": "未核销余额",
    "settlement_feedback_id": "关联结算版本",
    "age_days": "账龄天数", "overdue_days": "逾期天数", "aging_bucket": "逾期区间",
    "recognized_on": "确认日期", "due_on": "到期日", "source_record_key": "来源单号", "status_code": "状态",
    "receipt_id": "到账凭据", "allocation_id": "原核销凭据", "effective_on": "生效日", "refund_id": "退款凭据",
    "financial_record_key": "到账单号", "collection_amount": "到账金额", "business_period_month": "业务月份",
    "settlement_period_month": "结算月份", "occurred_at": "到账时间", "company_name": "报销公司",
    "department_id": "归属部门", "applicant_id": "申请人", "reimbursement_date": "报销日期",
    "applicant_name_snapshot": "单据报销人姓名", "department_name_snapshot": "单据部门名称",
    "voucher_no": "报销单号", "attachment_count": "附单张数", "total_amount": "报销合计",
    "over_budget_reason": "超支原因", "lines": "报销明细", "category_code": "一级科目",
    "subcategory_code": "二级科目", "description": "事由", "invoice_count": "发票张数", "remark": "备注",
    "month_reimbursement_total": "本月报销总额", "month_budget": "本月预算", "used_budget": "已用预算",
    "movements": "核销流水", "kind": "核销类型", "revision_no": "版本",
    "correction_reason":"办理说明", "corrected_amount":"更正后本金", "corrections":"应收更正记录",
    "approval_history":"办理记录", "approval_round":"提交轮次",
    "approved_line_no":"终审原单行号", "paid_on":"实际付款日", "payment_reference":"付款凭据号",
    "paid_amount":"本次付款金额", "expense_category_code":"项目费用科目", "payment_line_id":"付款行编号",
    "share_amount":"该项目分摊金额", "payment_history":"实际付款与成本归属",
    "approval_id":"终审记录编号", "assignment":"付款费用归属", "expense_input_id":"项目费用编号",
    "expense_allocation_id":"共享费用分摊编号",
    "operating_mapping":"报销实付的报表归类",
}


def _mask(value):
    return None if value is None else "***"


def _resource(key, name, model, writable, readonly, actions, path):
    """来源和应收使用同一项目归属，报销按单据上保存的部门归属。"""
    if model in (Reimbursement, BankEntry):
        ownership = lambda row: Ownership(department_id=row.department_id)
        departments = lambda ids: Q(department_id__in=ids)
    else:
        ownership = lambda row: Ownership(department_id=row.project.department_id)
        departments = lambda ids: Q(project__department_id__in=ids)
    fields = [FieldSpec("id", "记录编号", FieldClass.PUBLIC)]
    for field in (*writable, *readonly):
        label = "明细 · " + LABELS[field[5:]] if field.startswith("line_") else LABELS[field]
        fields.append(FieldSpec(field, label, FieldClass.CONTROLLED, writable=field in writable, masker=_mask))
    return ResourceSpec(
        key, name, f"finance.{key}.department.v1",
        OwnershipAdapter(ownership, lambda target: Ownership(department_id=target["department_id"]),
                         department_filter=departments, query_model=model),
        scopes=frozenset(("ALL", "DEPT", "DEPT_AND_CHILD", "CUSTOM")),
        actions=(ActionSpec("view", "查看"), ActionSpec("create", "登记", allows_write=True), *actions,
                 *(ActionSpec(code, rule.label, allows_write=bool(rule.fields or rule.optional),
                              state_rule="仅在允许的业务状态、有效版本和归属内办理")
                   for code,rule in RULES.get("finance."+key, {}).items())),
        fields=tuple(fields), menus=(MenuSpec("list", name, path=path),),
    )


CONFIRM = ActionSpec("confirm", "确认", state_rule="按原单状态与当前有效版本确认")
from .daily_declaration import APPLICATION, COLLECTION, PAYABLE, CASH
MODULE = ModuleSpec("finance", "财务管理", (
    APPLICATION, COLLECTION, PAYABLE, CASH,
    MANUAL_EXPENSE, SETTINGS, EXPENSE_MAPPING,
    _resource("bank_entry", "银行流水认领", BankEntry,
              ("department_id", "account_ref", "bank_reference", "payer", "occurred_at", "amount", "project_id", "correction_reason"),
              ("claimed", "remaining", "claims"), (ActionSpec("claim", "按品牌认领", allows_write=True,
                  state_rule="银行原流水有待认领金额，核销时应收已确认且两边余额足够"),
                  ActionSpec("void_unclaimed", "撤销未认领流水", allows_write=True,
                             state_rule="仅限未认领、未纳入日终核对的银行原流水")),
              "/finance/bank-entries"),
    with_list_menu(form_resource("company_report","公司经营月报",CompanyOperatingReport,"/finance/company-reports",
        {"id":"月报编号","period_month":"经营月份","revision_no":"出表版本","summary":"全公司经营额",
         "sources":"全项目原单","reason":"出表依据"},writable=("period_month","reason"))),
    with_list_menu(form_resource("operating_expenses", "经营费用月报", Reimbursement, "/finance/operating-expenses",
        {"id":"原单编号","period_month":"费用月份","entity":"凭据主体","summary":"可见凭据汇总","sources":"费用来源明细"})),
    _resource("receivable", "正式应收", Receivable, (*AR_CREATE, "settlement_feedback_id", "receipt_id", "effective_on", "allocation_id", "refund_id","correction_reason","corrected_amount"),
              ("balance", "age_days", "overdue_days", "aging_bucket", "status_code", "movements", "kind","corrections"),
              (CONFIRM, ActionSpec("allocate", "核销", allows_write=True, state_rule="同项目确认应收与到账且余额足够"),
               ActionSpec("reverse", "冲回", allows_write=True, state_rule="原核销尚有可冲回余额")), "/finance/receivables"),
    _resource("receipt", "回款记录", SettlementFeedback, (*CASH_CREATE,"correction_reason"), ("status_code", "revision_no"), (CONFIRM,), "/finance/receipts"),
    _resource("reimbursement", "费用报销", Reimbursement, (*EXPENSE_CREATE, *("line_" + k for k in LINE_KEYS),"correction_reason",
              "approved_line_no","paid_on","payment_reference","paid_amount","expense_category_code","payment_line_id","project_id","share_amount"),
              ("status_code", "total_amount","approval_history","approval_round","payment_history","approval_id",
               "applicant_name_snapshot", "department_name_snapshot",
               "assignment","expense_input_id","expense_allocation_id","operating_mapping"), (), "/finance/reimbursements"),
    INVOICE, INCOME, RECONCILIATION, PROJECT_INCOME, STATEMENTS,
    with_list_menu(form_resource("project_labor", "项目人工成本报表", MonthResult, "/finance/project-labor",
        {"id":"月结编号", "period_month":"业务月", "project_name":"项目名称", "revision_no":"月结版次",
         "selected_income_amount":"月结采用收入", "labor_cost":"项目人工成本", "labor_percent":"人工成本占比",
         "requires_source_review":"来源待复核"}, department_path="project_version.department_id")),
))
