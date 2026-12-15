"""财务逐笔核对同一笔项目支出。实付和经营费用分别按原单、历史部门和项目核验。"""
from calendar import monthrange

from django.db.models import Q

from apps.pm.models import Project, ProjectVersion
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from ..manual_expense_declaration import RESOURCE
from ..models import Reimbursement, ReimbursementPaymentLine, ReimbursementSubcategory
from .manual_expenses import cost_component, rows
from .operating_expense_sources import normalized_voucher
from .payments import project_share_amount


FIELD = "reimbursement_payment_id"
REIM = "finance.reimbursement"
READ = ("id", "company_name", "payment_history", "payment_line_id", "payment_reference", "approved_line_no",
        "paid_on", "paid_amount", "assignment", "project_id", "line_category_code", "line_subcategory_code", "expense_category_code")
SUBJECTS = {"MANAGEMENT_COST":"MANAGEMENT", "SALES_COST":"SALES"}
COMPANY_SUBJECTS = {"HANDLING_FEE":"FINANCIAL", "FINANCIAL_INTEREST":"FINANCIAL", "TAX_SURCHARGE":"TAX",
                    "NON_OPERATING":"NON_OPERATING"}
LEGACY_SUBJECTS = {"RENT_UTILITIES":"RENT_UTILITIES_RENOVATION", "LIVE_SUPPLIES":"LIVE_PROPS_PURCHASE"}


def subject_group(row):
    group = SUBJECTS.get(cost_component(row.expense_subject))
    return group or (COMPANY_SUBJECTS.get(row.expense_subject) if row.bearer_code == "COMPANY" else None)


def eligible(row):
    return not row.voided_at and row.bearer_code in ("PROJECT", "COMPANY") and row.amount > 0 and bool(subject_group(row))


def require_receipt_fields(policy, owner, fields):
    states = policy.read_fields(REIM, "view", owner)
    if any(states[key] != "PLAIN" for key in fields):
        raise PolicyDenied("field")


def project_access(policy, row):
    if row.bearer_code == "COMPANY":
        # 公司手录由原单权限控制。可选的实付还须逐笔按报销所属部门核权。
        policy.require_action(REIM, "view")
        return
    project = policy.scope("pm.project", "view").get(Project.objects.all(), row.project_id)
    for department in {row.department_id, project.department_id}:
        owner = Ownership(department_id=department)
        policy.require_object("pm.project", "view", owner)
        require_receipt_fields(policy, owner, READ)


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
        projects = {row.project_id} if row.project_id else set()
        fields = READ
        if payment.assignment == "SHARED":
            fields = (*READ, "share_amount", "expense_allocation_id")
            # 同时复核付款当前和原单采用的分摊范围，不能借另一项目份额反推被限制的金额。
            versions = set()
            for allocation in (payment.allocation, row.matched_allocation):
                if allocation is not None:
                    for part in allocation.shares_snapshot:
                        projects.add(part["project_id"])
                        versions.add(part["project_version_id"])
            departments = set(Project.objects.filter(pk__in=projects).values_list("department_id", flat=True))
            departments.update(ProjectVersion.timeline.filter(pk__in=versions).values_list("department_id", flat=True))
            for dept in departments:
                owner = Ownership(department_id=dept)
                policy.require_object("pm.project", "view", owner)
                require_receipt_fields(policy, owner, fields)
        require_receipt_fields(policy, claim, fields)
        return _full_expense_access(policy, claim, projects)
    except PolicyDenied:
        return False


def adopted_amount(row, payment):
    """公司承担按整笔实付核对，项目承担按直接金额或该项目在确认版的份额核对。"""
    if row.bearer_code == "COMPANY":
        if payment.assignment == "COMPANY" and payment.expense_input_id is None and payment.allocation_id is None:
            return payment.paid_amount
        return None
    fact = payment.expense_input
    if not fact or (fact.period_month != row.period_month or fact.status_code != "CONFIRMED"
            or fact.source_system_code != "MBOSS_REIMBURSEMENT" or fact.expense_key != f"REIM-PAY-{payment.pk}"
            or fact.expense_category_code != payment.expense_category_code or fact.amount != payment.paid_amount):
        return None
    if payment.assignment == fact.assignment_code == "DIRECT" and fact.project_id == row.project_id:
        return fact.amount
    allocation = payment.allocation
    if (payment.assignment == fact.assignment_code == "SHARED" and allocation is not None
            and allocation.expense_input_id == fact.pk and allocation.source_amount == fact.amount):
        return project_share_amount(allocation, row.project_id)
    return None


def matches(row, payment):
    """两端凭据号可各自编排。终审原行、月份、主体、承担方和金额均须对上。"""
    approval = payment.approval
    snapshot = approval.snapshot
    if (not eligible(row)
            or (approval.resource, approval.action, approval.to_state) != (REIM, "general_approve", "APPROVED")
            or not isinstance(snapshot, dict) or not isinstance(snapshot.get("lines"), list)
            or not isinstance(snapshot.get("company_name"), str)):
        return False
    selected = [item for item in snapshot["lines"] if isinstance(item, dict) and item.get("line_no") == payment.line_no]
    original_project = row.project_id if payment.assignment == "DIRECT" else None
    approved_line = (len(selected) == 1 and selected[0].get("project_id") == original_project
                     and (selected[0].get("category_code"), selected[0].get("subcategory_code"))
                     == (payment.category_code, payment.subcategory_code))
    subcategory = LEGACY_SUBJECTS.get(payment.subcategory_code, payment.subcategory_code)
    same_category = (subject_group(row) == payment.category_code
                     and subcategory in ("OTHER", row.expense_subject)
                     and (not row.project_detail or row.project_detail == payment.expense_category_code))
    return (approved_line and same_category and adopted_amount(row,payment) == row.amount
            and row.period_month == payment.paid_on.replace(day=1)
            and normalized_voucher(row.entity_name) == normalized_voucher(snapshot["company_name"]))


def query():
    return ReimbursementPaymentLine.objects.select_related("approval", "expense_input", "allocation")


def attached_elsewhere(row, payment):
    # 未批准的更正不解除旧确认版；最新草稿保留已选实付，两个原单不能同时占用。
    related = rows().filter(reimbursement_payment=payment)
    if payment.assignment == "SHARED":
        related = related.filter(project_id=row.project_id)
    return related.exclude(entity_name=row.entity_name, voucher_no=row.voucher_no, voucher_line=row.voucher_line).filter(
        Q(confirmed_at__isnull=False, newer_confirmed=False) | Q(newer=False)).exists()


def selection(policy, row, pk):
    payment = query().filter(pk=pk).first()
    if payment is None or not matches(row, payment) or not visible(policy, row, payment):
        raise PolicyDenied()
    return payment


def label(payment, row):
    result = (f"报销单 #{payment.approval.object_id} 第 {payment.line_no} 行 · {payment.payment_reference} · "
              f"{payment.paid_on} · {payment.paid_amount:.2f} 元 · {ReimbursementSubcategory(payment.subcategory_code).label}")
    if payment.assignment == "SHARED":
        allocation = row.matched_allocation if row.reimbursement_payment_id == payment.pk and row.matched_allocation_id else payment.allocation
        amount = project_share_amount(allocation, row.project_id)
        if amount is not None:
            result += f" · 本项目份额 {amount:.2f} 元（分摊 #{allocation.pk}）"
            current = project_share_amount(payment.allocation, row.project_id)
            if current != amount:
                result += f" · 当前份额 {current:.2f} 元，待财务复核" if current is not None else " · 当前分摊缺少该项目，待财务复核"
    if payment.assignment == "COMPANY":
        result += " · 公司承担"
    return result


def options(policy, row):
    """查询经办人可见、金额及月份相符、未被其他凭据行采用的实付。"""
    if row.bearer_code == "COMPANY":
        matching = Q(assignment="COMPANY", paid_amount=row.amount)
    else:
        matching = (Q(assignment="DIRECT", expense_input__project_id=row.project_id, paid_amount=row.amount)
                    | Q(assignment="SHARED", paid_amount__gte=row.amount, allocation__isnull=False))
    month = row.period_month
    end = month.replace(day=monthrange(month.year, month.month)[1])
    candidates = query().filter(matching, paid_on__range=(month,end), category_code=subject_group(row)).order_by("paid_on","pk")
    return [{"id":p.pk, "label":label(p,row)} for p in candidates if matches(row,p) and visible(policy,row,p)
            and not attached_elsewhere(row,p)]
