"""按最终审批快照登记分次付款，再把明确归属的成本交给项目月结。调用方已锁住该报销单。"""
from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from apps.finance.models import FinancialAction, ReimbursementPaymentLine, ReimbursementSubcategory
from kit import money
from apps.finance.services.receivables import _amount
from apps.pm.finance_input_models import ExpenseInput
from apps.pm.services.expense_allocation import confirm_expense_allocation, record_expense_allocation
from apps.pm.services.finance_inputs import confirm_expense_input, record_expense_input
from apps.pm.services.operations import _required_text


PAYMENT_ACTIONS = {"pay_line", "share_payment", "company_payment"}


def payment_rows(row):
    return ReimbursementPaymentLine.objects.filter(approval__resource="finance.reimbursement", approval__object_id=row.pk)


def selected(row, identifier):
    if type(identifier) is not int or identifier < 1:
        raise ValidationError("请选择本单的实际付款行。")
    payment = payment_rows(row).select_related("allocation", "expense_input", "approval").filter(pk=identifier).first()
    if not payment:
        raise ValidationError("本单没有这笔付款。")
    return payment


def target_projects(payment):
    """历史分摊份额的所有项目同样受动作及读取范围约束。"""
    projects = {part["project_id"] for part in payment.allocation.shares_snapshot} if payment.allocation_id else set()
    if payment.expense_input_id and payment.expense_input.project_id:
        projects.add(payment.expense_input.project_id)
    return projects


def project_share_amount(allocation, project_id):
    """读取指定确认版中该项目采用的份额，重复或不完整的来源须交财务核对。"""
    if not allocation or allocation.status_code != "CONFIRMED" or not isinstance(allocation.shares_snapshot, list):
        return None
    amounts = [part.get("amount") for part in allocation.shares_snapshot
               if isinstance(part, dict) and part.get("project_id") == project_id]
    if len(amounts) != 1 or not isinstance(amounts[0], str):
        return None
    try:
        amount = Decimal(amounts[0])
    except ArithmeticError:
        return None
    return amount if amount.is_finite() else None


def _post_expense(payment, actor, *, project_id=None, basis=None):
    key = f"REIM-PAY-{payment.pk}"
    source = record_expense_input(
        expense_key=key, period_month=payment.paid_on.replace(day=1), expense_category_code=payment.expense_category_code,
        amount=payment.paid_amount, project_id=project_id, assignment_code="DIRECT" if project_id else "SHARED",
        allocation_basis=basis, allocation_rule_version="F04" if basis else None, source_system_code="MBOSS_REIMBURSEMENT",
        source_record_key=f"REIM-{payment.approval.object_id}", source_line_key=f"FINAL-{payment.approval_id}-L{payment.line_no}-PAY{payment.pk}",
        source_version_key="1", source_reference=payment.payment_reference, actor_id=actor.pk,
    )
    return confirm_expense_input(source.pk, actor_id=actor.pk)


def final_approval(row):
    """选行和实际付款共同采用当前轮次唯一的终审快照。"""
    approvals = list(FinancialAction.objects.filter(
        resource="finance.reimbursement", object_id=row.pk, round_no=row.approval_round,
        action="general_approve", to_state="APPROVED",
    )[:2])
    if len(approvals) != 1 or not isinstance(approvals[0].snapshot.get("lines"), list):
        raise ValidationError("须先核对本轮唯一的终审明细快照，再登记实际付款。")
    return approvals[0]


def payable_lines(approval, balance_projects, department_balances):
    """按原行汇总同轮次的分次付款。无法读取完整付款范围时只显示获批资料。"""
    totals = dict(ReimbursementPaymentLine.objects.filter(approval=approval).values("line_no")
                  .annotate(total=Sum("paid_amount")).values_list("line_no", "total"))
    result = []
    for line in sorted(approval.snapshot["lines"], key=lambda part: part["line_no"]):
        number, project = line["line_no"], line["project_id"]
        part = {"approved_line_no": number, "description": line["description"],
                "subcategory": ReimbursementSubcategory(line["subcategory_code"]).label, "approved_amount": line["amount"]}
        if project in balance_projects or (project is None and department_balances):
            paid = totals.get(number, money.ZERO)
            part.update(paid_amount=money.fmt(paid), remaining_amount=money.fmt(money.sub(line["amount"], paid)))
        result.append(part)
    return result


def _pay(row, data, event, actor):
    approval = final_approval(row)
    number = str(data["approved_line_no"])
    if not number.isascii() or not number.isdecimal() or len(number) > 3:
        raise ValidationError("请填写终审原单的明细行号。")
    line = next((part for part in approval.snapshot["lines"] if part["line_no"] == int(number)), None)
    if line is None:
        raise ValidationError("终审原单中找不到这条明细。")
    try:
        paid_on = date.fromisoformat(data["paid_on"])
    except (TypeError, ValueError):
        raise ValidationError("请选择实际付款日。") from None
    if paid_on > timezone.localdate():
        raise ValidationError("实际付款日不能晚于今天。")
    amount = _amount(data["paid_amount"])
    voucher = _required_text(data["payment_reference"], "payment_reference", 128)
    category = data["expense_category_code"]
    if category not in ExpenseInput.Category.values:
        raise ValidationError("请选择项目费用接收科目。")
    entries = payment_rows(row).filter(approval=approval, line_no=line["line_no"])
    duplicate = entries.filter(payment_reference=voucher).first()
    if duplicate:
        if (duplicate.paid_on, duplicate.paid_amount, duplicate.expense_category_code) != (paid_on, amount, category):
            raise ValidationError("同一终审行和付款凭据已有其他金额、日期或科目。")
        return duplicate
    if payment_rows(row).filter(payment_reference=voucher).exclude(paid_on=paid_on).exists():
        raise ValidationError("同一付款凭据应使用同一付款日。")
    total = entries.aggregate(total=Sum("paid_amount", default=Decimal(0)))["total"]
    if total + amount > Decimal(line["amount"]):
        raise ValidationError("累计付款金额超过本次终审批准确认的行金额。")
    payment = ReimbursementPaymentLine.objects.create(
        approval=approval, payment_event=event, line_no=line["line_no"], paid_on=paid_on, paid_amount=amount,
        payment_reference=voucher, category_code=line["category_code"], subcategory_code=line["subcategory_code"],
        expense_category_code=category,
    )
    if line["project_id"]:
        payment.expense_input = _post_expense(payment, actor, project_id=line["project_id"])
        payment.assignment = "DIRECT"
        payment.save(update_fields=("expense_input", "assignment"))
    return payment


def apply_payment(row, action, data, event, actor):
    if action == "pay_line":
        payment = _pay(row, data, event, actor)
    else:
        payment = selected(row, data["payment_line_id"])
        if action == "company_payment":
            if payment.assignment != "UNASSIGNED":
                raise ValidationError("仅待归属付款可确认由公司承担。")
            payment.assignment = "COMPANY"
            payment.save(update_fields=("assignment",))
        else:
            if payment.assignment not in ("SHARED", "UNASSIGNED"):
                raise ValidationError("仅待归属或共享付款可分摊至项目。")
            if not payment.expense_input_id:
                payment.expense_input = _post_expense(payment, actor, basis=event.reason)
            previous = payment.allocation
            shares = {p["project_id"]:p["amount"] for p in previous.shares_snapshot} if previous else {}
            shares[data["project_id"]] = _amount(data["share_amount"])
            allocation = record_expense_allocation(
                expense_input_id=payment.expense_input.pk, request_key=f"FIN-PAY-ALLOC-{event.pk}", basis=event.reason,
                shares=[{"project_id":project, "amount":amount} for project, amount in shares.items()],
                supersedes_id=previous.pk if previous else None, correction_reason=event.reason if previous else None,
                actor_id=actor.pk,
            )
            payment.allocation = confirm_expense_allocation(allocation.pk, actor_id=actor.pk)
            payment.assignment = "SHARED"
            payment.save(update_fields=("assignment","expense_input","allocation"))
    event.round_no = payment.approval.round_no
    event.snapshot = {"payment_line_id":payment.pk, "approval_id":payment.approval_id, "line_no":payment.line_no,
                      "assignment":payment.assignment, "expense_input_id":payment.expense_input_id,
                      "allocation_id":payment.allocation_id}


def describe(payment):
    """随财务详情一并展示冻结的两级科目、付款及已确认的分摊去向。"""
    allocation = payment.allocation
    return {
        "payment_line_id":payment.pk, "approval_round":payment.approval.round_no, "approval_id":payment.approval_id,
        "approved_line_no":payment.line_no, "paid_on":payment.paid_on, "payment_reference":payment.payment_reference,
        "paid_amount":payment.paid_amount, "category_code":payment.category_code, "subcategory_code":payment.subcategory_code,
        "expense_category_code":ExpenseInput.Category(payment.expense_category_code).label,
        "assignment":{"DIRECT":"直接项目","UNASSIGNED":"待归属","COMPANY":"公司承担","SHARED":"共享分摊"}[payment.assignment],
        "expense_input_id":payment.expense_input_id,"allocation_id":payment.allocation_id,
        "project_id": payment.expense_input.project_id if payment.expense_input_id else None,
        "shares": "、".join(f"{p['project_name']} {p['amount']}" for p in allocation.shares_snapshot) if allocation else "",
        "unallocated_amount":allocation.unallocated_amount if allocation else (payment.paid_amount if payment.assignment=="UNASSIGNED" else 0),
    }
