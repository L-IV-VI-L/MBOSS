"""生成已确认绩效结果及指定范围人员月成本的隔离核对文件。"""

from collections import Counter
from itertools import chain

from django.core.exceptions import ValidationError
from django.db.models import Case, Exists, OuterRef, Q, Value, When

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import RecordStatus, SpecialEvent
from apps.hr.payroll_models import PayrollLine
from apps.hr.performance_input_models import PerformanceInput
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.employee_costs import get_employee_month_cost_amount
from apps.hr.services.handoff_csv import render_handoff_csv
from apps.hr.services.payroll import _amount
from apps.hr.services.performance_inputs import _month, performance_sources_need_review
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.org.models import Department


CONFIRMED = RecordStatus.CONFIRMED
CURRENT, NEEDS_REVIEW, HISTORICAL = "CURRENT", "NEEDS_REVIEW", "HISTORICAL"
PERFORMANCE_FIELDS = (
    "performance_item_id", "revision_no", "period_month", "employee_id", "employment_id", "employee_no",
    "category_code", "member_plan_id", "plan_version_id", "performance_input_id", "special_event_id", "net_amount",
    "version_state_code", "payroll_adoption_code",
)
COST_FIELDS = (
    "employee_month_cost_id", "revision_no", "period_month", "employee_id", "department_id", "cost_basis_code",
    "currency_code", "cost_amount", "version_state_code",
)
PERFORMANCE_EMPTY = "所选核算月和范围没有已确认的绩效结果。"
COST_EMPTY = "所选核算月和范围没有已确认的人员成本。"


def _export_id(value, field):
    if value is None:
        return None
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValidationError({field: "请选择有效的记录标识。"})
    return value


def _performance_rows(month, result_id):
    confirmed = PerformanceItem.objects.filter(status_code=CONFIRMED)
    newer = Exists(confirmed.filter(item_key=OuterRef("item_key"), revision_no__gt=OuterRef("revision_no")))
    results = confirmed.filter(period_month=month)
    results = results.filter(~newer) if result_id is None else results.filter(pk=result_id)
    newer_input = PerformanceInput.objects.filter(
        status_code=CONFIRMED, input_key=OuterRef("performance_input__input_key"),
        revision_no__gt=OuterRef("performance_input__revision_no"),
    )
    newer_event = SpecialEvent.objects.filter(
        status_code=CONFIRMED, event_key=OuterRef("special_event__event_key"),
        revision_no__gt=OuterRef("special_event__revision_no"),
    )
    input_needs_review = Q(performance_input_id__isnull=False) & (
        ~Q(performance_input__status_code=CONFIRMED) | Exists(newer_input) | performance_sources_need_review("performance_input_id")
    )
    event_needs_review = Q(special_event_id__isnull=False) & (~Q(special_event__status_code=CONFIRMED) | Exists(newer_event))
    return results.annotate(version_state_code=Case(
        When(newer, then=Value(HISTORICAL)),
        When(input_needs_review | event_needs_review, then=Value(NEEDS_REVIEW)),
        default=Value(CURRENT),
    ))


def _newer_confirmed_cost(confirmed):
    return Exists(confirmed.filter(employee_id=OuterRef("employee_id"), revision_no__gt=OuterRef("revision_no")))


def _employee_cost_rows(month, *, department_id=None, cost_id=None):
    confirmed = EmployeeMonthCost.objects.filter(period_month=month, status_code=CONFIRMED)
    newer = _newer_confirmed_cost(confirmed)
    if cost_id is not None:
        return confirmed.filter(pk=cost_id).annotate(version_state_code=Case(When(newer, then=Value(HISTORICAL)), default=Value(CURRENT)))
    # 先判定最新确认版本，再匹配固定部门，避免向旧部门交付改归属前的版本。
    rows = confirmed.filter(~newer)
    if department_id is not None:
        rows = rows.filter(department_id=department_id)
    return rows.annotate(version_state_code=Value(CURRENT))


def list_employee_cost_export_departments(period_month):
    """列出该月有当前确认人员成本的历史归属部门，保留空部门的逐条交接入口。"""
    rows = _employee_cost_rows(_month(period_month)).filter(department_id__isnull=False)
    departments = Department.objects.filter(pk__in=rows.values("department_id")).order_by("name", "pk")
    return [{"id": pk, "label": name} for pk, name in departments.values_list("pk", "name")]


def _cost_scope(period_month, department_id, cost_id):
    month = _month(period_month)
    department_id, cost_id = _export_id(department_id, "department_id"), _export_id(cost_id, "cost_id")
    if (department_id is None) == (cost_id is None):
        raise ValidationError("请选择一个成本归属部门或一个明确成本版本。")
    if department_id is not None and not Department.objects.filter(pk=department_id).exists():
        raise ValidationError({"department_id": "成本归属部门不存在。"})
    return month, department_id, cost_id


def _status(rows, *, exact_id, empty_message):
    # 只查询确认与复核状态，不解密金额。
    counts = Counter(rows.values_list("version_state_code", flat=True))
    total = counts.total()
    if exact_id is not None and total == 0:
        raise ValidationError(empty_message)
    return {"record_count": total, "needs_review_count": counts[NEEDS_REVIEW], "historical_count": counts[HISTORICAL],
            "can_export": total > 0, "status_code": "READY" if total > 0 else "EMPTY"}


def get_performance_results_export_status(*, period_month, result_id=None):
    """核对当前已确认绩效结果，或同月明确选择的已确认结果版本。"""
    month, result_id = _month(period_month), _export_id(result_id, "result_id")
    return {"period_month": month.isoformat(), "result_id": result_id,
            **_status(_performance_rows(month, result_id), exact_id=result_id, empty_message=PERFORMANCE_EMPTY)}


def get_employee_costs_export_status(*, period_month, department_id=None, cost_id=None):
    """核对一个历史归属部门或一条明确的已确认人员成本。"""
    month, department_id, cost_id = _cost_scope(period_month, department_id, cost_id)
    rows = _employee_cost_rows(month, department_id=department_id, cost_id=cost_id)
    return {"period_month": month.isoformat(), "department_id": department_id, "cost_id": cost_id,
            **_status(rows, exact_id=cost_id, empty_message=COST_EMPTY)}


def _required_rows(queryset, empty_message):
    rows = queryset.iterator(chunk_size=200)
    first = next(rows, None)
    if first is None:
        raise ValidationError(empty_message)
    return chain((first,), rows)


def _performance_amount(row):
    try:
        amount = get_performance_item_amounts(row).net_amount
    except (ArithmeticError, KeyError, TypeError, ValueError):
        raise ValidationError("已确认绩效金额无法安全核对。") from None
    return _amount(amount, signed=True)


def _performance_export_rows(rows):
    for row in rows:
        yield {
            "performance_item_id": row.pk, "revision_no": row.revision_no, "period_month": row.period_month.isoformat(),
            "employee_id": row.employee_id, "employment_id": row.employment_id, "employee_no": row.employment.employee_no,
            "category_code": row.category_code, "member_plan_id": row.member_plan_id, "plan_version_id": row.plan_version_id,
            "performance_input_id": row.performance_input_id, "special_event_id": row.special_event_id,
            "net_amount": _performance_amount(row), "version_state_code": row.version_state_code,
            "payroll_adoption_code": "ADOPTED" if row.adopted else "NOT_ADOPTED",
        }


def export_performance_results_csv(*, period_month, result_id=None):
    """交付冻结净额、实际来源及直接入薪状态。待复核金额仅供对账。"""
    month, result_id = _month(period_month), _export_id(result_id, "result_id")
    frozen_wages = PayrollLine.objects.filter(performance_item_id=OuterRef("pk"), payroll_record__gross_confirmed_at__isnull=False)
    frozen_wages = frozen_wages.exclude(Q(payroll_record__status_code=RecordStatus.VOID) | Q(payroll_record__batch__status_code=RecordStatus.VOID))
    results = _performance_rows(month, result_id).annotate(adopted=Exists(frozen_wages)).select_related("employment")
    rows = _required_rows(results.order_by("employee_id", "pk"), PERFORMANCE_EMPTY)
    return render_handoff_csv(PERFORMANCE_FIELDS, _performance_export_rows(rows), text_fields=("employee_no", "category_code"))


def _cost_export_rows(rows):
    for row in rows:
        try:
            amount = get_employee_month_cost_amount(row)
        except (ArithmeticError, KeyError, TypeError, ValueError):
            raise ValidationError("已确认成本金额无法安全核对。") from None
        yield {
            "employee_month_cost_id": row.pk, "revision_no": row.revision_no, "period_month": row.period_month.isoformat(),
            "employee_id": row.employee_id, "department_id": row.department_id, "cost_basis_code": row.cost_basis_code,
            "currency_code": row.currency_code, "cost_amount": _amount(amount), "version_state_code": row.version_state_code,
        }


def export_employee_month_costs_csv(*, period_month, department_id=None, cost_id=None):
    """按明确部门或来源版本交付人员成本合计。保留确认时的归属。"""
    month, department_id, cost_id = _cost_scope(period_month, department_id, cost_id)
    costs = _employee_cost_rows(month, department_id=department_id, cost_id=cost_id)
    rows = _required_rows(costs.order_by("employee_id", "pk"), COST_EMPTY)
    return render_handoff_csv(COST_FIELDS, _cost_export_rows(rows), text_fields=("cost_basis_code", "currency_code"))
