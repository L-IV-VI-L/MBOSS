"""正式单据维护动作共用状态、必填字段和权限声明，动作名同时用于页面及写入接口。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    label: str
    states: tuple
    fields: tuple = ()
    optional: tuple = ()


APPROVAL = {
    "DEPARTMENT": ("dept_approve", "部门经理审批", "LEADER"),
    "LEADER": ("lead_approve", "分管领导审批", "FINANCE"),
    "FINANCE": ("finance_approve", "财务审批", "GENERAL"),
    "GENERAL": ("general_approve", "总经理审批", "APPROVED"),
}
PENDING = tuple(APPROVAL)
CASH_FIELDS = (
    "collection_amount",
    "occurred_at",
    "business_period_month",
    "settlement_period_month",
    "correction_reason",
)
AR_FIELDS = ("receivable_no", "recognized_on", "due_on", "source_record_key", "amount")
EXPENSE_FIELDS = ("company_name", "reimbursement_date", "voucher_no", "attachment_count", "lines")
RULES = {
    "finance.receivable": {
        "edit": Command("编辑应收草稿", ("DRAFT",), AR_FIELDS, ("settlement_feedback_id",)),
        "void_draft": Command("作废草稿", ("DRAFT", "INCOMPLETE"), ("correction_reason",)),
        "complete": Command("补齐期初资料", ("INCOMPLETE",), ("recognized_on", "due_on", "source_record_key")),
        "correct_amount": Command(
            "更正应收金额", ("CONFIRMED",), ("corrected_amount", "effective_on", "correction_reason")
        ),
    },
    "finance.receipt": {
        "edit": Command("修改草稿", ("DRAFT",), CASH_FIELDS),
        "void_draft": Command("作废草稿", ("DRAFT",), ("correction_reason",)),
        "revise": Command("更正回款", ("CONFIRMED",), CASH_FIELDS),
    },
    "finance.reimbursement": {
        "pay_line": Command("登记实际付款", ("APPROVED",), ("approved_line_no","paid_on","payment_reference","paid_amount","expense_category_code")),
        "share_payment": Command("登记共享分摊", ("APPROVED",), ("payment_line_id","project_id","share_amount","correction_reason")),
        "company_payment": Command("确认公司承担", ("APPROVED",), ("payment_line_id","correction_reason")),
        "edit": Command("继续编辑", ("DRAFT", "RETURNED"), EXPENSE_FIELDS, ("over_budget_reason",)),
        "discard": Command("删除草稿", ("DRAFT",)),
        "submit": Command("提交审批", ("DRAFT", "RETURNED")),
        "withdraw": Command("撤回", PENDING, ("correction_reason",)),
        "send_back": Command("退回修改", PENDING, ("correction_reason",)),
        **{
            action: Command(label, (state,), (), ("correction_reason",))
            for state, (action, label, _) in APPROVAL.items()
        },
    },
}
