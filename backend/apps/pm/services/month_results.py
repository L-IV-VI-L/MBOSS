"""以已确认经营来源生成和冻结项目月度结果。"""

from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.hr.models import Employee
from apps.finance.services import commission_costs
from apps.pm.allocation_models import LaborAllocationSource
from apps.pm.models import ConfirmationStatus, ExpenseAllocation, ExpenseInput, MonthlyFinanceInput, MonthlyMetric, ProjectVersion, SettlementFeedback
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.expense_allocation import (
    expense_origin, expense_origin_filter, expense_source_review_details, get_confirmed_project_expense_shares,
    lock_expense_roots, verify_current_expense_consumption,
)
from apps.pm.services.finance_inputs import _month, _optional_text, operating_settlements, original_month_input
from apps.pm.services.operations import _get, _mark_confirmed, _project_lock
from .business_costs import cost_parts, current_metric
from kit import money


CONFIRMED = ConfirmationStatus.CONFIRMED
KIND = MonthResultSource.Kind
COMPONENT = MonthResultSource.Component
VERSION = "PM_MONTH_ACTUAL_SETTLEMENT_V2"
EXPENSE_COMPONENTS = (COMPONENT.BUSINESS_COST, COMPONENT.MANAGEMENT_COST, COMPONENT.SALES_COST)
BASE_SOURCE_ID_FIELDS = ("settlement_feedback_id", "monthly_finance_input_id", "expense_input_id", "labor_allocation_id")
SOURCE_ID_FIELDS = (*BASE_SOURCE_ID_FIELDS, "expense_allocation_id")
VALUE_FIELDS = (
    "recognized_income_amount", "selected_income_amount", "business_cost", "labor_cost", "management_cost",
    "sales_expense", "total_cost", "profit_amount", "result_basis_code", "income_basis_code", "incomplete_reason",
)


def _id(value, field):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({field: "请选择有效的来源记录。"})
    return value


def _optional_id(value, field):
    return None if value is None else _id(value, field)


def _month_end(month):
    if month.year == 9999 and month.month == 12:
        raise ValidationError({"period_month": "归属月超出可用期间。"})
    return date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def _snapshot_amount(value):
    return format(value, ".2f") if value is not None else None


def _money_sum(values):
    amount = money.sum_money(values)
    DecimalValidator(18, 2)(amount)
    return amount


def _newer_confirmed_source(model, keys, relation=""):
    return Exists(model.objects.filter(
        status_code=CONFIRMED, revision_no__gt=OuterRef(f"{relation}revision_no"),
        **{field: OuterRef(f"{relation}{field}") for field in keys},
    ))


def _latest_confirmed(model, keys, **scope):
    return model.objects.filter(status_code=CONFIRMED, **scope).filter(~_newer_confirmed_source(model, keys))


def _project_version(project_id, version_id, month, end):
    zone = timezone.get_default_timezone()
    first = datetime.combine(month, time.min, tzinfo=zone)
    stop = datetime.combine(end, time.min, tzinfo=zone)
    return _get(
        ProjectVersion.timeline.filter(effective_from_at__lt=stop).filter(
            Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=first)
        ), "project_version_id", pk=version_id, project_id=project_id,
    )


def _metric(project_id, month, metric_id, field):
    if metric_id is None:
        return None
    return _get(
        _latest_confirmed(MonthlyMetric, ("project_id", "period_month")),
        field, pk=metric_id, project_id=project_id, period_month=month,
    )


def _rows_by_ids(query, ids, field):
    rows = query.in_bulk(ids)
    if len(rows) != len(ids):
        raise ValidationError({field: "有来源不属于当前项目和期间，或已被确认更正。"})
    return [rows[identifier] for identifier in ids]


def _inputs(*, project_version_id, settlement_feedback_ids, expense_sources, complete_cost_components,
            include_sales_expense, finance_input_id, allocation_batch_id, current_month_metric_id, previous_month_metric_id,
            shared_expense_sources=(), additional_labor_batch_ids=()):
    if not isinstance(additional_labor_batch_ids, (tuple, list)):
        raise ValidationError("额外分摊批次须为编号列表。")
    extra_batches = [_id(pk, "additional_labor_batch_ids") for pk in additional_labor_batch_ids]
    if len(extra_batches) != len(set(extra_batches)) or allocation_batch_id in extra_batches or extra_batches and allocation_batch_id is None:
        raise ValidationError("主分摊批次不能为空，人工分摊批次不能重复。")
    if not isinstance(settlement_feedback_ids, (tuple, list)):
        raise ValidationError({"settlement_feedback_ids": "请提供结算来源列表。"})
    feedback_ids = [_id(identifier, "settlement_feedback_ids") for identifier in settlement_feedback_ids]
    if len(set(feedback_ids)) != len(feedback_ids):
        raise ValidationError({"settlement_feedback_ids": "同一结算来源不得重复采用。"})
    if not isinstance(expense_sources, (tuple, list)):
        raise ValidationError({"expense_sources": "请提供费用来源和用途列表。"})
    expenses = {}
    for item in expense_sources:
        if not isinstance(item, dict) or set(item) != {"expense_input_id", "component_code"}:
            raise ValidationError({"expense_sources": "请为每项费用明确来源和用途。"})
        identifier = _id(item["expense_input_id"], "expense_input_id")
        code = item["component_code"]
        if code not in EXPENSE_COMPONENTS or identifier in expenses:
            raise ValidationError({"expense_sources": "费用用途无效，或同一费用被重复采用。"})
        expenses[identifier] = code
    if not isinstance(shared_expense_sources, (tuple, list)):
        raise ValidationError({"shared_expense_sources": "请提供共享费用分摊和用途列表。"})
    shared = {}
    for item in shared_expense_sources:
        if not isinstance(item, dict) or set(item) != {"expense_allocation_id", "component_code"}:
            raise ValidationError({"shared_expense_sources": "请为每项共享费用明确分摊版本和用途。"})
        identifier = _id(item["expense_allocation_id"], "expense_allocation_id")
        code = item["component_code"]
        if code not in EXPENSE_COMPONENTS or identifier in shared:
            raise ValidationError({"shared_expense_sources": "共享费用用途无效，或同一份额被重复采用。"})
        shared[identifier] = code
    if not isinstance(complete_cost_components, (tuple, list)) or any(
        code not in EXPENSE_COMPONENTS for code in complete_cost_components
    ) or len(set(complete_cost_components)) != len(complete_cost_components):
        raise ValidationError({"complete_cost_components": "请选择已核对完整且不重复的费用类别。"})
    if include_sales_expense is not None and type(include_sales_expense) is not bool:
        raise ValidationError({"include_sales_expense": "请明确销售费用是否计入总成本。"})
    return {
        "project_version_id": _id(project_version_id, "project_version_id"),
        "settlement_feedback_ids": sorted(feedback_ids),
        "expense_sources": [{"expense_input_id": identifier, "component_code": expenses[identifier]} for identifier in sorted(expenses)],
        # 空列表沿用既有快照形状，早期月结草稿仍可原样复核。
        **({"shared_expense_sources": [{"expense_allocation_id": identifier, "component_code": shared[identifier]}
                                       for identifier in sorted(shared)]} if shared else {}),
        "complete_cost_components": sorted(complete_cost_components),
        "include_sales_expense": include_sales_expense,
        "finance_input_id": _optional_id(finance_input_id, "finance_input_id"),
        "allocation_batch_id": _optional_id(allocation_batch_id, "allocation_batch_id"),
        # 空列表沿用原快照，旧版签认和重试仍可复用。
        **({"additional_labor_batch_ids": sorted(extra_batches)} if extra_batches else {}),
        "current_month_metric_id": _optional_id(current_month_metric_id, "current_month_metric_id"),
        "previous_month_metric_id": _optional_id(previous_month_metric_id, "previous_month_metric_id"),
    }


def _line(kind, component, reference_field, row_id, amount, basis):
    return {
        "source_kind_code": kind, "component_code": component, reference_field: row_id,
        "used_amount": amount, "consumption_key": f"{kind}:{row_id}:{component}", "basis_snapshot": basis,
    }


def _source_basis(record):
    basis = {
        "source_system_code": record.source_system_code, "source_record_key": record.source_record_key,
        "source_version_key": record.source_version_key, "source_line_key": record.source_line_key,
        "revision_no": record.revision_no,
    }
    if isinstance(record, ExpenseInput) and record.source_system_code == "MBOSS_REIMBURSEMENT":
        from apps.finance.models import ReimbursementPaymentLine
        payment = ReimbursementPaymentLine.objects.filter(expense_input_id=record.pk).select_related("approval").first()
        if payment:
            basis.update(payment_reference=payment.payment_reference, paid_on=payment.paid_on.isoformat(),
                         approval_round=payment.approval.round_no, approved_line_no=payment.line_no)
    return basis


def _expense_rows(project_id, month, sources):
    ids = [entry["expense_input_id"] for entry in sources]
    return _rows_by_ids(
        _latest_confirmed(
            ExpenseInput, ("expense_key",), project_id=project_id, period_month=month, assignment_code=ExpenseInput.Assignment.DIRECT,
        ), ids, "expense_sources",
    )


def _lock_month_expenses(inputs, replacing_result_id):
    direct = ExpenseInput.objects.filter(pk__in=[item["expense_input_id"] for item in inputs["expense_sources"]])
    allocated = ExpenseAllocation.objects.filter(
        pk__in=[item["expense_allocation_id"] for item in inputs.get("shared_expense_sources", ())],
    )
    expense_rows = direct | ExpenseInput.objects.filter(pk__in=allocated.values("expense_input_id"))
    finance_ids = {inputs["finance_input_id"]} if inputs["finance_input_id"] else set()
    if replacing_result_id is not None:
        # 连同本项目撤掉的旧来源一并上锁，使跨项目的净占用检查串行。
        previous = MonthResultSource.objects.filter(result_id=replacing_result_id)
        expense_rows |= ExpenseInput.objects.filter(pk__in=previous.values("expense_input_id"))
        finance_ids.update(previous.exclude(monthly_finance_input_id=None).values_list("monthly_finance_input_id", flat=True))
    finance_rows = []
    for snapshot in MonthlyFinanceInput.objects.filter(pk__in=finance_ids):
        if snapshot.base_cost is not None or snapshot.expense_rate is not None:
            finance_rows.append(original_month_input(snapshot, includes_cost_entry=True))
        if snapshot.sales_expense is not None:
            finance_rows.append(original_month_input(snapshot, includes_cost_entry=False))
    if None in finance_rows:
        raise ValidationError("请核对月度财务输入的成本及销售费用来源。")
    origins = {expense_origin(row): row for row in (*expense_rows, *finance_rows)}
    if not origins:
        return
    matching = Q(*[expense_origin_filter(row) for row in origins.values()], _connector=Q.OR)
    # 两种录入入口对同一原单使用同一锁集合，费用首版锁总在月度输入锁之前。
    lock_expense_roots(set(ExpenseInput.objects.filter(matching).values_list("expense_key", flat=True)))
    list(MonthlyFinanceInput.objects.select_for_update().filter(matching).order_by("pk").values_list("pk", flat=True))


def _labor_rows(batch_id, project_id, month):
    if batch_id is None:
        return ()
    from apps.pm.services.allocations import get_confirmed_project_allocations

    return get_confirmed_project_allocations(batch_id=batch_id, project_id=project_id, period_month=month)


def _sources(project_id, month, inputs):
    rows = []
    feedbacks = _rows_by_ids(
        operating_settlements(SettlementFeedback.objects.filter(project_id=project_id), month)
        .filter(settlement_amount__isnull=False), inputs["settlement_feedback_ids"], "settlement_feedback_ids",
    )
    if len({row.financial_record_key.casefold() for row in feedbacks}) != len(feedbacks):
        raise ValidationError({"settlement_feedback_ids": "同一财务结算单不得重复作为收入。"})
    for record in feedbacks:
        rows.append(_line(
            KIND.SETTLEMENT, COMPONENT.RECOGNIZED_INCOME, "settlement_feedback_id", record.id, record.settlement_amount,
            {**_source_basis(record), "financial_record_key": record.financial_record_key,
             "business_period_month": record.business_period_month.isoformat(), "settled_at": record.occurred_at.isoformat(),
             "amount_field": "settlement_amount",
             "settlement_period_month": record.settlement_period_month.isoformat()},
        ))

    finance_input_id = inputs["finance_input_id"]
    original_cost_rows = set()
    if finance_input_id is not None:
        record = _get(
            _latest_confirmed(MonthlyFinanceInput, ("project_id", "period_month")),
            "finance_input_id", pk=finance_input_id, project_id=project_id, period_month=month,
        )
        if record.base_cost is not None or record.expense_rate is not None:
            origin = original_month_input(record, includes_cost_entry=True)
            if origin is None:
                raise ValidationError("缺少主营成本的登记来源。")
            original_cost_rows.add(expense_origin(origin))
            metric = current_metric(project_id, month) if record.expense_rate else None
            variable, total = cost_parts(record, metric)
            if total is None:
                raise ValidationError("请补齐基础成本及已确认的项目月 GSV 后再核对主营成本。")
            details = {**_source_basis(origin), "adopted_field": "base_cost"}
            if origin.pk != record.pk:
                details["original_input_id"] = origin.pk
            if record.expense_rate is not None:
                details.update(base_cost=format(record.base_cost, "f"), expense_rate=format(record.expense_rate, "f"),
                               proportional_cost=format(variable, "f"), cost_metric_id=metric.pk if metric else None,
                               cost_gsv=format(metric.final_gsv, "f") if metric else None)
            rows.append(_line(KIND.MONTHLY_FINANCE, COMPONENT.BUSINESS_COST, "monthly_finance_input_id", record.id, total, details))
        if record.sales_expense is not None:
            origin = original_month_input(record, includes_cost_entry=False)
            if origin is None:
                raise ValidationError("缺少销售费用的登记来源。")
            original_cost_rows.add(expense_origin(origin))
            details = {**_source_basis(origin), "adopted_field": "sales_expense"}
            if origin.pk != record.pk:
                details["original_input_id"] = origin.pk
            rows.append(_line(KIND.MONTHLY_FINANCE, COMPONENT.SALES_COST, "monthly_finance_input_id", record.id,
                              record.sales_expense, details))
    selected_expenses = inputs["expense_sources"]
    for record, selection in zip(_expense_rows(project_id, month, selected_expenses), selected_expenses):
        component = selection["component_code"]
        origin = expense_origin(record)
        if origin in original_cost_rows:
            raise ValidationError({"expense_sources": "同一原始费用行不得通过多个入口或科目重复采用。"})
        original_cost_rows.add(origin)
        rows.append(_line(
            KIND.EXPENSE, component, "expense_input_id", record.id, record.amount,
            {**_source_basis(record), "expense_key": record.expense_key, "expense_category_code": record.expense_category_code},
        ))
    shared = inputs.get("shared_expense_sources", ())
    if shared:
        allocations = get_confirmed_project_expense_shares(
            project_id=project_id, period_month=month, allocation_ids=[item["expense_allocation_id"] for item in shared],
        )
        for item in shared:
            allocation, share = allocations[item["expense_allocation_id"]]
            record = allocation.expense_input
            component = item["component_code"]
            origin = expense_origin(record)
            if origin in original_cost_rows:
                raise ValidationError({"shared_expense_sources": "同一原始费用行不得通过多项成本来源或用途重复采用。"})
            original_cost_rows.add(origin)
            row = _line(
                KIND.SHARED_EXPENSE, component, "expense_allocation_id", allocation.pk, money.d(share["amount"]),
                {**_source_basis(record), "expense_key": record.expense_key, "expense_category_code": record.expense_category_code,
                 "allocation_revision": allocation.revision_no, "allocation_basis": allocation.basis,
                 "source_amount": _snapshot_amount(allocation.source_amount), "unallocated_amount": _snapshot_amount(allocation.unallocated_amount),
                 "project_share": share},
            )
            row.update(expense_input_id=record.pk, consumption_key=f"{KIND.SHARED_EXPENSE}:{allocation.pk}:{project_id}")
            rows.append(row)
    for batch in (inputs["allocation_batch_id"], *inputs.get("additional_labor_batch_ids", ())):
        for allocation in sorted(_labor_rows(batch, project_id, month), key=lambda row: row.pk):
            rows.append(_line(
                KIND.LABOR, COMPONENT.LABOR_COST, "labor_allocation_id", allocation.pk, allocation.allocated_amount,
                {"allocation_batch_id": batch, "allocation_source_id": allocation.source_id},
            ))
    return rows


def _summarize(lines, inputs, commissions=None):
    adopted = {key: [row["used_amount"] for row in lines if row["component_code"] == key]
               for key in (*EXPENSE_COMPONENTS, COMPONENT.RECOGNIZED_INCOME, COMPONENT.LABOR_COST)}
    income = _money_sum(adopted[COMPONENT.RECOGNIZED_INCOME]) if adopted[COMPONENT.RECOGNIZED_INCOME] else None
    labor = _money_sum(adopted[COMPONENT.LABOR_COST]) if adopted[COMPONENT.LABOR_COST] else None
    regular_labor = labor
    if commissions:
        # 工资分摊尚未齐备时仍列出已归月的提成，项目月结保留待补状态。
        labor = money.add(labor or 0, commissions["total"])
    business, management, sales = (
        _money_sum(adopted[code]) if code in inputs["complete_cost_components"] else None for code in EXPENSE_COMPONENTS
    )
    includes_sales = inputs["include_sales_expense"]
    missing = []
    for value, reason in (
        (income, "确认收入"), (business, "主营成本范围"), (management, "管理费用范围"), (regular_labor, "人工分摊"),
        (includes_sales, "销售费用是否计入总成本"),
    ):
        if value is None:
            missing.append(reason)
    if includes_sales is True and sales is None:
        missing.append("销售费用范围")
    complete_cost = all(value is not None for value in (business, management, regular_labor, includes_sales))
    total = None
    if complete_cost and (includes_sales is False or sales is not None):
        total = _money_sum((business, management, labor, sales) if includes_sales else (business, management, labor))
    profit = None if income is None or total is None else money.sub(income, total)
    # 本业绩月计提的利润提成不得递归扣减自身的计算基数。其他月份归入的成本仍按财务决定计入。
    before = money.add(profit, commissions["same_performance_month"]) if commissions and profit is not None else profit
    if profit is not None:
        DecimalValidator(18, 2)(profit)
        DecimalValidator(18, 2)(before)
    return {
        "recognized_income_amount": income, "selected_income_amount": income, "business_cost": business,
        "labor_cost": labor, "management_cost": management, "sales_expense": sales, "total_cost": total, "profit_amount": profit,
        "precommission_profit": before,
        "result_basis_code": MonthResult.Basis.INCOMPLETE if missing else MonthResult.Basis.CONFIRMED,
        "income_basis_code": MonthResult.IncomeBasis.UNRESOLVED if income is None else MonthResult.IncomeBasis.RECOGNIZED,
        "incomplete_reason": "待补齐：" + "、".join(missing) if missing else None,
    }


def preview_month_result(*, project_id, period_month, **selection):
    """在调用方的一致读快照内复用月结取数与汇总，正式确认仍须锁内重验。"""
    inputs = _inputs(current_month_metric_id=None, previous_month_metric_id=None, **selection)
    lines = _sources(project_id, period_month, inputs)
    verify_current_expense_consumption(project_id, period_month, lines)
    return _summarize(lines, inputs, commission_costs.snapshot(project_id, period_month))


def _line_manifest(row):
    return {
        **{key: row.get(key) for key in BASE_SOURCE_ID_FIELDS},
        **({"expense_allocation_id": row["expense_allocation_id"]} if row.get("expense_allocation_id") is not None else {}),
        "source_kind_code": row["source_kind_code"], "component_code": row["component_code"],
        "consumption_key": row["consumption_key"], "basis_snapshot": row["basis_snapshot"],
        "used_amount": None if row["source_kind_code"] == KIND.LABOR else _snapshot_amount(row["used_amount"]),
    }


def _calculate(project_id, month, inputs, replacing_result_id=None):
    end = _month_end(month)
    _project_version(project_id, inputs["project_version_id"], month, end)
    current = _metric(project_id, month, inputs["current_month_metric_id"], "current_month_metric_id")
    if month == date.min and inputs["previous_month_metric_id"] is not None:
        raise ValidationError({"previous_month_metric_id": "该期间没有可用上月。"})
    previous_month = (month - timedelta(days=1)).replace(day=1) if month != date.min else None
    previous = _metric(project_id, previous_month, inputs["previous_month_metric_id"], "previous_month_metric_id")
    if inputs["allocation_batch_id"] is not None:
        # 同一员工锁串行工资、社保更正和采用其成本的月结确认。
        employees = LaborAllocationSource.objects.filter(
            batch_id__in=(inputs["allocation_batch_id"], *inputs.get("additional_labor_batch_ids", ())),
            allocations__project_id=project_id,
        ).order_by().values("employee_month_cost__employee_id")
        list(Employee.objects.select_for_update().filter(pk__in=employees).order_by("pk").values_list("pk", flat=True))
    _lock_month_expenses(inputs, replacing_result_id)
    lines = _sources(project_id, month, inputs)
    commissions = commission_costs.snapshot(project_id, month)
    values = _summarize(lines, inputs, commissions)
    snapshot = {
        "inputs": inputs, "sources": [_line_manifest(row) for row in lines],
        "current_metric_gsv": format(current.final_gsv, "f") if current and current.final_gsv is not None else None,
        "previous_metric_gsv": format(previous.final_gsv, "f") if previous and previous.final_gsv is not None else None,
        "amounts": {field: _snapshot_amount(value) for field, value in values.items() if field.endswith("_cost")
                    or field in ("recognized_income_amount", "selected_income_amount", "sales_expense", "profit_amount")},
    }
    if commissions:
        snapshot["profit_commissions"] = commissions
    return values, lines, snapshot


@transaction.atomic
def record_month_result(
    *, project_id, period_month, project_version_id, settlement_feedback_ids=(), expense_sources=(),
    complete_cost_components=(), include_sales_expense=None, finance_input_id=None, allocation_batch_id=None,
    current_month_metric_id=None, previous_month_metric_id=None, supersedes_id=None, correction_reason=None,
    shared_expense_sources=(), additional_labor_batch_ids=(), reviewed_source_digest=None, actor_id=None,
):
    """保存明确选择的月度来源及结果。缺失保持待补齐，修订新增版本。"""
    month = _month(period_month, "period_month")
    project = _project_lock(_id(project_id, "project_id"))
    previous_id = _optional_id(supersedes_id, "supersedes_id")
    reason = _optional_text(correction_reason, "correction_reason", 4000)
    if (previous_id is None) != (reason is None):
        raise ValidationError({"correction_reason": "更正须引用前版并提供更正原因。"})
    inputs = _inputs(
        project_version_id=project_version_id, settlement_feedback_ids=settlement_feedback_ids, expense_sources=expense_sources,
        complete_cost_components=complete_cost_components, include_sales_expense=include_sales_expense,
        finance_input_id=finance_input_id, allocation_batch_id=allocation_batch_id, current_month_metric_id=current_month_metric_id,
        previous_month_metric_id=previous_month_metric_id, shared_expense_sources=shared_expense_sources,
        additional_labor_batch_ids=additional_labor_batch_ids,
    )
    if reviewed_source_digest is not None:
        inputs["reviewed_source_digest"] = reviewed_source_digest
    versions = MonthResult.objects.filter(project=project, period_month=month)
    existing = versions.filter(supersedes_id=previous_id).first()
    if existing is not None and existing.calculation_snapshot.get("inputs") == inputs and existing.remark == reason:
        return existing
    latest = versions.order_by("-revision_no").first()
    if previous_id != (latest.id if latest else None):
        raise ValidationError({"supersedes_id": "请在项目该月的当前经营结果版本上更正。"})
    values, lines, snapshot = _calculate(project.id, month, inputs)
    result = MonthResult.objects.create(
        **values, project=project, period_month=month, revision_no=latest.revision_no + 1 if latest else 1,
        supersedes_id=previous_id, project_version_id=inputs["project_version_id"], finance_input_id=finance_input_id,
        allocation_batch_id=allocation_batch_id, current_month_metric_id=current_month_metric_id,
        previous_month_metric_id=previous_month_metric_id, calculation_version=VERSION, calculation_snapshot=snapshot,
        status_code=ConfirmationStatus.INCOMPLETE if values["incomplete_reason"] else ConfirmationStatus.DRAFT,
        remark=reason, created_by_id=actor_id, updated_by_id=actor_id,
    )
    MonthResultSource.objects.bulk_create([
        MonthResultSource(
            result=result, line_no=number, created_by_id=actor_id, updated_by_id=actor_id,
            # 个人分摊额从原始加密分摊行复核，月度结果只存项目级人工合计。
            **({**row, "used_amount": None} if row["source_kind_code"] == KIND.LABOR else row),
        )
        for number, row in enumerate(lines, start=1)
    ])
    return result


@transaction.atomic
def confirm_month_result(result_id, *, actor_id=None):
    """复核所用版本仍有效及计算一致后，冻结完整经营结果。"""
    reference = _get(MonthResult.objects.only("project_id"), "result_id", pk=_id(result_id, "result_id"))
    _project_lock(reference.project_id)
    result = _get(MonthResult.objects.select_for_update(), "result_id", pk=result_id)
    if result.status_code == CONFIRMED:
        return result
    if result.status_code != ConfirmationStatus.DRAFT or result.revisions.exists() or result.calculation_version != VERSION:
        raise ValidationError({"result_id": "请选择当前且资料齐备的经营结果。"})
    current = get_confirmed_month_result(project_id=result.project_id, period_month=result.period_month)
    values, lines, snapshot = _calculate(
        result.project_id, result.period_month, result.calculation_snapshot["inputs"], current.pk if current else None,
    )
    saved = result.sources.order_by("line_no").values(
        "source_kind_code", "component_code", "consumption_key", "basis_snapshot", "used_amount", *SOURCE_ID_FIELDS,
    )
    if (
        result.calculation_snapshot != snapshot or any(getattr(result, field) != values[field] for field in VALUE_FIELDS)
        or (result.precommission_profit is not None and result.precommission_profit != values["precommission_profit"])
        or [_line_manifest(row) for row in saved] != snapshot["sources"]
    ):
        raise ValidationError({"result_id": "经营来源或口径已有变化，请建立新的修订并复核。"})
    verify_current_expense_consumption(result.project_id, result.period_month, lines)
    return _mark_confirmed(result, actor_id)


def get_confirmed_month_result(*, project_id, period_month):
    """返回项目月度当前确认版本，未确认修订保留原生效结果。"""
    return _latest_confirmed(
        MonthResult, ("project_id", "period_month"), project_id=_id(project_id, "project_id"),
        period_month=_month(period_month, "period_month"),
    ).first()


def _used_source_needs_review(model, field, keys):
    return Q(**{f"{field}_id__isnull": False}) & (
        ~Q(**{f"{field}__status_code": CONFIRMED}) | _newer_confirmed_source(model, keys, f"{field}__")
    )


def month_result_source_reviews(result_ids):
    """按已采用的来源行核对当前确认版本，原结果及冻结金额继续留存。"""
    if not result_ids:
        return {}
    from apps.pm.services.allocations import labor_batch_needs_review, labor_cost_needs_review

    grouped = {}

    def add(result_id, component, code, message):
        grouped.setdefault(result_id, {}).setdefault((code, message), set()).add(component)

    # 财务改月后，新旧两个月均核对当时冻结的归属编号，不改写历史确认结果。
    from apps.finance.models import CommissionCostAssignment
    results = list(MonthResult.objects.filter(pk__in=result_ids).only("project_id", "period_month", "calculation_snapshot"))
    by_month = {}
    effective = CommissionCostAssignment.objects.filter(project_id__in={r.project_id for r in results},
        cost_month__in={r.period_month for r in results}, successor__isnull=True).order_by("pk")
    for project_id, month, pk in effective.values_list("project_id", "cost_month", "pk"):
        by_month.setdefault((project_id, month), []).append(pk)
    for result in results:
        adopted = result.calculation_snapshot.get("profit_commissions", {}).get("assignment_ids", [])
        if adopted != by_month.get((result.project_id, result.period_month), []):
            add(result.pk, COMPONENT.LABOR_COST, "COMMISSION_MONTH_CHANGED", "利润提成成本归属已变更，请核对财务原单并重算月结。")

    # 旧版确认月结保持冻结。原单的最终结款金额或实际日期与旧口径不符时提示更正。
    old_income = MonthResultSource.objects.filter(result_id__in=result_ids, settlement_feedback_id__isnull=False).exclude(
        result__calculation_version=VERSION).values_list(
        "result_id", "used_amount", "result__period_month", "settlement_feedback__settlement_amount", "settlement_feedback__occurred_at")
    for result_id, used, month, final, when in old_income:
        if used != final or timezone.localdate(when).replace(day=1) != month:
            add(result_id, COMPONENT.RECOGNIZED_INCOME, "ACTUAL_SETTLEMENT_CHANGED", "旧版采用的收入与实际结款月或最终金额有差异。")

    # 比例支出冻结项目月 GSV 版本，后续品牌对账更正需重算成本。
    cost_lines = MonthResultSource.objects.filter(result_id__in=result_ids, monthly_finance_input_id__isnull=False,
        component_code=COMPONENT.BUSINESS_COST, basis_snapshot__cost_metric_id__isnull=False)
    frozen = [(pk, basis.get("cost_metric_id")) for pk, basis in cost_lines.values_list("result_id", "basis_snapshot")]
    active = set(_latest_confirmed(MonthlyMetric, ("project_id", "period_month")).filter(
        pk__in=[metric for _, metric in frozen if metric]).values_list("pk", flat=True))
    for result_id, metric in frozen:
        if metric and metric not in active:
            add(result_id, COMPONENT.BUSINESS_COST, "COST_GSV_REVISED", "按比例计算支出所采用的项目月 GSV 已更正。")

    # 全量核对版本还须识别月结后新增的收入、费用、分摊或尚未归集的实播人员。
    from .close_review import ClosingSources
    current = {}
    reviewed = MonthResult.objects.filter(pk__in=result_ids, calculation_snapshot__inputs__reviewed_source_digest__isnull=False)
    for result in reviewed.select_related("project_version"):
        scope = (result.project_version_id, result.period_month)
        if scope not in current:
            current[scope] = ClosingSources(result.project_version, result.period_month)
        sources = current[scope]
        adopted = result.calculation_snapshot["inputs"]
        comparisons = (
            (COMPONENT.RECOGNIZED_INCOME, set(adopted["settlement_feedback_ids"]) != {r.pk for r in sources.income}),
            (COMPONENT.LABOR_COST, bool(sources.labor_issue) or set(filter(None,(
                adopted["allocation_batch_id"], *adopted.get("additional_labor_batch_ids", ())))) != set(sources.labor)),
        )
        for component, changed in comparisons:
            if changed:
                add(result.pk, component, "FULL_SCOPE_CHANGED", "完整月结范围内现有来源已变化，请重新核对。")
        if sources.digest != adopted["reviewed_source_digest"]:
            old_direct = {s["expense_input_id"] for s in adopted["expense_sources"]}
            old_shared = {s["expense_allocation_id"] for s in adopted.get("shared_expense_sources", ())}
            if (old_direct != {f.row.pk for f in sources.expenses if f.share_id is None}
                or old_shared != {f.share_id for f in sources.expenses if f.share_id is not None}
                or adopted["finance_input_id"] != (sources.finance.pk if sources.finance else None)):
                for component in (COMPONENT.BUSINESS_COST,COMPONENT.MANAGEMENT_COST,COMPONENT.SALES_COST):
                    add(result.pk, component, "FULL_SCOPE_CHANGED", "完整月结范围内现有来源已变化，请重新核对。")

    for row in expense_source_review_details(result_ids):
        add(*row)
    labor = Q(labor_allocation_id__isnull=False)
    affected = MonthResultSource.objects.filter(result_id__in=result_ids).annotate(
        settlement_changed=_used_source_needs_review(SettlementFeedback, "settlement_feedback", ("feedback_key",)),
        finance_changed=_used_source_needs_review(MonthlyFinanceInput, "monthly_finance_input", ("project_id", "period_month")),
        batch_changed=labor & labor_batch_needs_review("labor_allocation__source__batch__"),
        labor_cost_changed=labor & labor_cost_needs_review("labor_allocation__source__"),
    ).filter(Q(settlement_changed=True) | Q(finance_changed=True) | Q(batch_changed=True) | Q(labor_cost_changed=True))
    for line in affected.order_by("result_id", "line_no").values(
        "result_id", "component_code", "settlement_changed", "finance_changed", "batch_changed", "labor_cost_changed",
        "settlement_feedback__financial_record_key", "monthly_finance_input__source_record_key",
        "labor_allocation__source__batch__batch_code",
    ):
        result_id, component = line["result_id"], line["component_code"]
        if line["settlement_changed"]:
            reference = line["settlement_feedback__financial_record_key"]
            add(result_id, component, "SETTLEMENT_REVISED", f"结算单 {reference} 的确认收入来源已改版或失效。")
        if line["finance_changed"]:
            reference = line["monthly_finance_input__source_record_key"]
            add(result_id, component, "MONTHLY_FINANCE_REVISED", f"月度财务来源 {reference} 已改版或失效。")
        batch_code = line["labor_allocation__source__batch__batch_code"]
        if line["batch_changed"]:
            add(result_id, component, "LABOR_ALLOCATION_REVISED", f"人工分摊批次 {batch_code} 已改版或失效。")
        if line["labor_cost_changed"]:
            add(result_id, component, "LABOR_COST_REVISED", f"人工分摊批次 {batch_code} 采用的本品牌人员成本已改版或失效。")
    return {
        result_id: [{"code": code, "message": message, "component_codes": sorted(components)}
                    for (code, message), components in reasons.items()]
        for result_id, reasons in grouped.items()
    }


def month_result_review_payload(result, reasons):
    """按原版销售费用处理范围标记受影响金额，保留无关字段。"""
    fields_by_component = {
        COMPONENT.RECOGNIZED_INCOME: "recognized_income_amount", COMPONENT.BUSINESS_COST: "business_cost",
        COMPONENT.LABOR_COST: "labor_cost", COMPONENT.MANAGEMENT_COST: "management_cost", COMPONENT.SALES_COST: "sales_expense",
    }
    components = {code for reason in reasons for code in reason["component_codes"]}
    fields = {fields_by_component[code] for code in components if code in fields_by_component}
    if "recognized_income_amount" in fields:
        fields.update(("selected_income_amount", "profit_amount"))
    if fields & {"business_cost", "labor_cost", "management_cost"} or (
        "sales_expense" in fields and result.calculation_snapshot["inputs"].get("include_sales_expense") is True
    ):
        fields.update(("total_cost", "profit_amount"))
    expense_reasons = [reason["message"] for reason in reasons if reason["code"] in {"EXPENSE_REVISED", "SHARED_ALLOCATION_REVISED"}]
    return {
        "requires_source_review": bool(reasons), "source_review_reasons": reasons, "source_review_fields": sorted(fields),
        "requires_expense_review": bool(expense_reasons), "expense_review_reasons": expense_reasons,
    }
