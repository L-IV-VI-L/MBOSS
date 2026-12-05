"""财务逐笔核对同一笔项目支出。实付和经营费用分别按原单、历史部门和项目核验。"""
from django.db.models import Q

from apps.pm.models import Project
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from ..manual_expense_declaration import RESOURCE
from ..models import Reimbursement, ReimbursementPaymentLine, ReimbursementSubcategory
from .manual_expenses import cost_component, rows
from .operating_expense_sources import normalized_voucher


FIELD = "reimbursement_payment_id"
REIM = "finance.reimbursement"
READ = ("id", "company_name", "payment_history", "payment_line_id", "payment_reference", "approved_line_no",
        "paid_on", "paid_amount", "assignment", "project_id", "line_category_code", "line_subcategory_code", "expense_category_code")
SUBJECTS = {"MANAGEMENT_COST":"MANAGEMENT", "SALES_COST":"SALES"}
LEGACY_SUBJECTS = {"RENT_UTILITIES":"RENT_UTILITIES_RENOVATION", "LIVE_SUPPLIES":"LIVE_PROPS_PURCHASE"}


def eligible(row):
    return row.bearer_code == "PROJECT" and row.amount > 0 and cost_component(row.expense_subject) in SUBJECTS


def project_access(policy, row):
    project = policy.scope("pm.project", "view").get(Project.objects.all(), row.project_id)
    for department in {row.department_id, project.department_id}:
        owner = Ownership(department_id=department)
        policy.require_object("pm.project", "view", owner)
        states = policy.read_fields(REIM, "view", owner)
        if any(states[key] != "PLAIN" for key in READ):
            raise PolicyDenied("field")


def can_choose(policy, row):
    if not eligible(row):
        return False
    try:
        if policy.read_fields(RESOURCE, "view", row)[FIELD] != "PLAIN":
            return False
        policy.require_write_fields(RESOURCE, "revise", row, (FIELD, "correction_reason"))
        project_access(policy, row)
        return True
    except PolicyDenied:
        return False


def visible(policy, row, payment):
    """与报销原单的付款历史共用原单、项目可见性，随后校验付款所用字段。"""
    from ..workbench import _full_expense_access
    try:
        project_access(policy, row)
        claim = policy.scope(REIM, "view").get(Reimbursement.objects.all(), payment.approval.object_id)
        states = policy.read_fields(REIM, "view", claim)
        return (_full_expense_access(policy, claim, (row.project_id,))
                and all(states[key] == "PLAIN" for key in READ))
    except PolicyDenied:
        return False


def matches(row, payment):
    """终审行、实付与项目成本必须能逐层对上。两端凭据号和行号可由不同系统编排。"""
    approval = payment.approval
    snapshot = approval.snapshot
    if (not eligible(row) or payment.assignment != "DIRECT" or not payment.expense_input_id
            or (approval.resource, approval.action, approval.to_state) != (REIM, "general_approve", "APPROVED")
            or not isinstance(snapshot, dict) or not isinstance(snapshot.get("lines"), list)
            or not isinstance(snapshot.get("company_name"), str)):
        return False
    selected = [item for item in snapshot["lines"] if isinstance(item, dict) and item.get("line_no") == payment.line_no]
    expense = payment.expense_input
    approved_line = (len(selected) == 1 and selected[0].get("project_id") == row.project_id
                     and (selected[0].get("category_code"), selected[0].get("subcategory_code"))
                     == (payment.category_code, payment.subcategory_code))
    project_posting = (expense.project_id == row.project_id and expense.status_code == "CONFIRMED"
                       and expense.assignment_code == "DIRECT" and expense.source_system_code == "MBOSS_REIMBURSEMENT"
                       and expense.expense_key == f"REIM-PAY-{payment.pk}" and expense.expense_category_code == payment.expense_category_code)
    subcategory = LEGACY_SUBJECTS.get(payment.subcategory_code, payment.subcategory_code)
    same_category = (SUBJECTS[cost_component(row.expense_subject)] == payment.category_code
                     and subcategory in ("OTHER", row.expense_subject)
                     and (not row.project_detail or row.project_detail == payment.expense_category_code))
    return (approved_line and project_posting and same_category and expense.amount == row.amount == payment.paid_amount
            and expense.period_month == row.period_month == payment.paid_on.replace(day=1)
            and normalized_voucher(row.entity_name) == normalized_voucher(snapshot["company_name"]))


def query():
    return ReimbursementPaymentLine.objects.select_related("approval", "expense_input")


def attached_elsewhere(row, payment):
    # 未批准的更正不解除旧确认版；最新草稿保留已选实付，两个原单不能同时占用。
    return rows().filter(reimbursement_payment=payment).exclude(entity_name=row.entity_name,
        voucher_no=row.voucher_no, voucher_line=row.voucher_line).filter(
        Q(confirmed_at__isnull=False, newer_confirmed=False) | Q(newer=False)).exists()


def selection(policy, row, pk):
    payment = query().filter(pk=pk).first()
    if payment is None or not matches(row, payment) or not visible(policy, row, payment):
        raise PolicyDenied()
    return payment


def label(payment):
    return (f"报销单 #{payment.approval.object_id} 第 {payment.line_no} 行 · {payment.payment_reference} · "
            f"{payment.paid_on} · {payment.paid_amount:.2f} 元 · {ReimbursementSubcategory(payment.subcategory_code).label}")


def options(policy, row):
    """查询经办人可见、金额及月份相符、未被其他凭据行采用的实付。"""
    candidates = query().filter(assignment="DIRECT", expense_input__project_id=row.project_id,
        expense_input__period_month=row.period_month, paid_amount=row.amount,
        category_code=SUBJECTS[cost_component(row.expense_subject)]).order_by("paid_on", "pk")
    return [{"id":p.pk, "label":label(p)} for p in candidates if matches(row,p) and visible(policy,row,p)
            and not attached_elsewhere(row,p)]
