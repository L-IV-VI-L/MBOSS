"""月度维护按前版选择的来源系列复核并确认新版本，缺失或失效来源由原核算服务拒绝。"""
from copy import deepcopy

from django.core.exceptions import ValidationError

from apps.pm.models import (
    ConfirmationStatus, ExpenseAllocation, ExpenseInput, LaborAllocationBatch, MonthlyFinanceInput,
    MonthlyMetric, MonthResultSource, SettlementFeedback,
)
from .month_results import confirm_month_result, month_result_source_reviews, record_month_result
from .operating_rollups import get_monthly_operating_rollup, record_operating_rollup
from .operations import _project_lock, confirm_monthly_metric


def month_sources(row):
    """仅返回项目级依据与版本；原件、原始凭证和个人成本仍由各来源的专门接口读取。"""
    if isinstance(row, MonthlyMetric):
        review = get_monthly_operating_rollup(project_id=row.project_id, period_month=row.period_month)
        return {"source_summary": row.source_reference or row.source_system_code, "source_version": row.source_version_key,
                "review_summary": "经营日来源已齐" if review["is_ready"] else "经营日来源待补齐"}
    reviews = month_result_source_reviews([row.pk]).get(row.pk, [])
    sources = sorted({MonthResultSource.Kind(kind).label for kind in row.sources.values_list("source_kind_code", flat=True)})
    review_labels = {
        "SETTLEMENT_REVISED":"结算单已更正", "MONTHLY_FINANCE_REVISED":"月度财务输入已更正",
        "LABOR_ALLOCATION_REVISED":"人工分摊已更正", "LABOR_COST_REVISED":"已采用的人工成本已更正",
        "EXPENSE_REVISED":"费用来源已更正","SHARED_ALLOCATION_REVISED":"共享费用分摊已更正",
    }
    return {"source_summary": "、".join(sources), "source_version": row.calculation_version,
            "review_summary": "；".join(sorted({review_labels.get(r["code"],"来源待复核") for r in reviews})) or "所用来源当前有效"}


def adopted_source_rows(row):
    """提供项目级确认依据编号；个人分摊统一显示批次，经营日只呈现冻结时采用的场次编号。"""
    if isinstance(row, MonthlyMetric):
        days = row.input_manifest.get("rollup", {}).get("days", [])
        return [{"source_summary":day.get("business_date"), "source_version":
                 "、".join(str(session["session_id"]) for session in day.get("sessions", [])) or "无实播"}
                for day in days]
    result = []
    links = {"TERMS":"terms_id","SETTLEMENT":"settlement_feedback_id","MONTHLY_FINANCE":"monthly_finance_input_id",
             "EXPENSE":"expense_input_id","SHARED_EXPENSE":"expense_allocation_id"}
    for line in row.sources.select_related("labor_allocation__source").order_by("line_no"):
        if line.source_kind_code == MonthResultSource.Kind.LABOR:
            identifier = line.labor_allocation.source.batch_id
            label = "人工分摊批次"
        else:
            identifier = getattr(line,links[line.source_kind_code])
            label = line.get_source_kind_code_display()
        descriptor = {"source_summary":f"{label} · {line.get_component_code_display()}", "source_version":identifier}
        if descriptor not in result:
            result.append(descriptor)
    return result


def current_id(model, pk, keys):
    if pk is None:
        return None
    original = model.objects.get(pk=pk)
    match = {key:getattr(original,key) for key in keys}
    latest = model.objects.filter(status_code=ConfirmationStatus.CONFIRMED, **match).order_by("-revision_no").first()
    if latest is None:
        raise ValidationError("所选来源系列已无有效的确认版本。")
    return latest.pk


def confirm_new_month(row, reason, gsv_source, key, actor):
    """相同项目在一个事务中确定依据和生成确认版，保持费用用途、收入选择和分摊范围。"""
    _project_lock(row.project_id)
    latest = type(row).objects.filter(project_id=row.project_id, period_month=row.period_month,
                                      status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").first()
    if latest is None or latest.pk != row.pk:
        raise ValidationError("当前月版本已经变化，请刷新后重新核对。")
    if isinstance(row, MonthlyMetric):
        source = get_monthly_operating_rollup(project_id=row.project_id, period_month=row.period_month)
        draft = record_operating_rollup(project_id=row.project_id, period_month=row.period_month,
                                       project_version_id=row.project_version_id, rollup_token=source["rollup_token"],
                                       source_record_key=key, review_reference=reason, gsv_source_id=gsv_source, actor_id=actor)
        return confirm_monthly_metric(draft.pk, actor_id=actor)
    fields = {"project_version_id", "settlement_feedback_ids", "expense_sources", "complete_cost_components",
              "include_sales_expense", "finance_input_id", "allocation_batch_id", "current_month_metric_id",
              "previous_month_metric_id"}
    inputs = deepcopy(row.calculation_snapshot.get("inputs"))
    if not isinstance(inputs, dict) or fields - inputs.keys() or inputs.keys() - (fields | {"shared_expense_sources"}):
        raise ValidationError("原月结缺少可复算的来源明细。")
    inputs["settlement_feedback_ids"] = [current_id(SettlementFeedback, pk, ("feedback_key",))
                                         for pk in inputs["settlement_feedback_ids"]]
    for source in inputs["expense_sources"]:
        source["expense_input_id"] = current_id(ExpenseInput, source["expense_input_id"], ("expense_key",))
    for source in inputs.get("shared_expense_sources", []):
        source["expense_allocation_id"] = current_id(ExpenseAllocation, source["expense_allocation_id"], ("expense_root_id",))
    for field, model, keys in (
        ("finance_input_id", MonthlyFinanceInput, ("project_id", "period_month")),
        ("allocation_batch_id", LaborAllocationBatch, ("batch_code",)),
        ("current_month_metric_id", MonthlyMetric, ("project_id", "period_month")),
        ("previous_month_metric_id", MonthlyMetric, ("project_id", "period_month")),
    ):
        inputs[field] = current_id(model,inputs[field],keys)
    draft = record_month_result(project_id=row.project_id, period_month=row.period_month, supersedes_id=row.pk,
                                correction_reason=reason, actor_id=actor, **inputs)
    return confirm_month_result(draft.pk, actor_id=actor)
