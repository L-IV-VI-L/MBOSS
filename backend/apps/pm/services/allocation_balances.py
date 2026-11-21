"""按记录范围核对已确认人工分摊和共享费用的未分配余额。"""

from decimal import localcontext

from django.db.models import Exists, OuterRef, Sum
from django.db.models.functions import Lower

from apps.org.models import Department
from apps.pm.allocation_models import LaborAllocationBatch, LaborAllocationSource
from apps.pm.finance_input_models import ExpenseAllocation, ExpenseInput
from apps.pm.models import ConfirmationStatus
from apps.pm.services.allocations import labor_batch_needs_review, labor_cost_needs_review
from apps.pm.services.expense_allocation import EXPENSE_ORIGIN_FIELDS, _current_confirmed, get_current_expense_allocations
from apps.pm.services.finance_inputs import _month
from kit.money import sum_money


CONFIRMED = ConfirmationStatus.CONFIRMED
NEEDS_REVIEW = "NEEDS_REVIEW"
PLAN_PENDING = "PLAN_PENDING"
UNASSIGNED = ExpenseInput.Assignment.UNASSIGNED


def _labor_batches(month):
    # 批次余额覆盖整批成本来源，任一来源换版都会阻断整批余额作为当前金额。
    stale = LaborAllocationSource.objects.filter(batch_id=OuterRef("pk")).filter(labor_cost_needs_review())
    return LaborAllocationBatch.objects.filter(period_month=month).exclude(labor_batch_needs_review()).annotate(
        costs_need_review=Exists(stale),
    )


def _labor_row(batch):
    return {
        "id": batch.pk, "batch_code": batch.batch_code, "revision_no": batch.revision_no, "rule_version": batch.rule_version,
        "coverage_code": batch.coverage_code, "department_id": batch.department_id,
        "department_name": batch.department.name if batch.department_id is not None else None,
        "status_code": NEEDS_REVIEW if batch.costs_need_review else CONFIRMED,
        "review_reason": "LABOR_COST_REVISED" if batch.costs_need_review else None,
        "source_count": batch.coverage_snapshot.get("source_count"),
        "source_cost_total": batch.source_cost_total, "allocated_total": batch.allocated_total,
        "unallocated_total": batch.unallocated_total, "rounding_difference": batch.rounding_difference,
    }


def _expense_sources(month):
    origin = {f"normalized_{field}": Lower(field) for field in EXPENSE_ORIGIN_FIELDS}
    sources = ExpenseInput.objects.alias(**origin).filter(
        period_month=month, assignment_code__in=(ExpenseInput.Assignment.SHARED, UNASSIGNED),
    )
    # 与分摊采用门禁使用相同原单据身份，确认的别名不能形成可汇总的余额。
    # 原单据编号可以含百分号或下划线，用规范化后的等值比较保留原字符。
    aliases = ExpenseInput.objects.alias(**origin).filter(
        status_code=CONFIRMED, **{field: OuterRef(field) for field in origin},
    ).exclude(expense_key=OuterRef("expense_key"))
    return _current_confirmed(sources, "expense_key").annotate(origin_needs_review=Exists(aliases))


def _expense_row(source, current, previous):
    if source.origin_needs_review:
        status, reason = NEEDS_REVIEW, "EXPENSE_SOURCE_ALIAS"
    elif source.assignment_code == UNASSIGNED:
        status, reason = UNASSIGNED, None
    elif current is not None:
        status, reason = CONFIRMED, None
    elif previous is not None:
        status, reason = NEEDS_REVIEW, "EXPENSE_SOURCE_REVISED"
    else:
        status, reason = PLAN_PENDING, None
    active = current if status == CONFIRMED else None
    return {
        "expense_input_id": source.pk, "expense_key": source.expense_key, "source_record_key": source.source_record_key,
        "expense_revision_no": source.revision_no, "assignment_code": source.assignment_code,
        "category_name": source.get_expense_category_code_display(), "department_id": source.department_id,
        "department_name": source.department.name if source.department_id is not None else None,
        "source_amount": source.amount, "status_code": status, "review_reason": reason,
        "allocation_id": active.pk if active else None, "allocation_revision_no": active.revision_no if active else None,
        "allocated_amount": active.allocated_amount if active else None, "unallocated_amount": active.unallocated_amount if active else None,
        "previous_allocation_id": previous.pk if previous and active is None else None,
        "previous_allocation_revision_no": previous.revision_no if previous and active is None else None,
    }


def _expense_rows(sources, month):
    current = {row.expense_input_id: row for row in get_current_expense_allocations(month).filter(
        expense_input_id__in=[source.pk for source in sources],
    )}
    history = _current_confirmed(ExpenseAllocation.objects.filter(
        expense_root__expense_key__in=[source.expense_key for source in sources],
    ), "expense_root_id").select_related("expense_root")
    previous = {row.expense_root.expense_key: row for row in history}
    return [_expense_row(source, current.get(source.pk), previous.get(source.expense_key)) for source in sources]


def _confirmed_subtotal(items, field):
    values = [row[field] for row in items if row["status_code"] == CONFIRMED]
    with localcontext() as calculation:
        calculation.prec = 48
        return sum_money(values) if values else None


def _coverage(items, matched_count, balance_field):
    return {
        "items": items, "matched_count": matched_count, "returned_count": len(items), "is_capped": matched_count > len(items),
        "known_unallocated_subtotal": _confirmed_subtotal(items, balance_field),
        "needs_review_count": sum(row["status_code"] == NEEDS_REVIEW for row in items),
    }


def get_allocation_balances(*, period_month, row_limit, department_id=None):
    """核对可追溯的分摊来源小计。部门按来源已记录关联精确筛选。"""
    month = _month(period_month, "period_month")
    batches, expenses = _labor_batches(month), _expense_sources(month)
    department_ids = set(batches.exclude(department_id=None).values_list("department_id", flat=True))
    department_ids.update(expenses.exclude(department_id=None).values_list("department_id", flat=True))
    if department_id is not None:
        batches = batches.filter(department_id=department_id)
        expenses = expenses.filter(department_id=department_id)
    labor_rows = [
        _labor_row(row) for row in batches.select_related("department").order_by("batch_code", "pk")[:row_limit]
    ]
    expense_sources = list(expenses.select_related("department").order_by("expense_key", "pk")[:row_limit])
    expense_rows = _expense_rows(expense_sources, month)
    return {
        "period_month": month, "department_id": department_id,
        "departments": list(Department.objects.filter(pk__in=department_ids).order_by("name", "pk").values("id", "name")),
        "labor": {
            **_coverage(labor_rows, batches.count(), "unallocated_total"),
            "known_rounding_subtotal": _confirmed_subtotal(labor_rows, "rounding_difference"),
        },
        "expenses": {
            **_coverage(expense_rows, expenses.count(), "unallocated_amount"),
            "pending_count": sum(row["status_code"] == PLAN_PENDING for row in expense_rows),
            "unassigned_count": sum(row["status_code"] == UNASSIGNED for row in expense_rows),
        },
    }


def get_month_unassigned_balances(month):
    """返回全月尚无品牌去向的金额，独立于代运营项目筛选。"""
    labor = _labor_batches(month).filter(costs_need_review=False).aggregate(amount=Sum("unallocated_total"))
    expenses = list(_expense_sources(month).select_related("department"))
    rows = _expense_rows(expenses, month)
    unassigned = [row["source_amount"] for row in rows if row["status_code"] == UNASSIGNED]
    with localcontext() as calculation:
        calculation.prec = 48
        return {
            "scope_code": "MONTH_WITHOUT_PROJECT",
            "labor_unallocated_amount": labor["amount"],
            "shared_expense_unallocated_amount": _confirmed_subtotal(rows, "unallocated_amount"),
            "expense_without_project_amount": sum_money(unassigned) if unassigned else None,
        }
