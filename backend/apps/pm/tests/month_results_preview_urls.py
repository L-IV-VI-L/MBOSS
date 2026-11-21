"""隔离预览的项目月度经营结果和可采用来源。"""

from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from apps.pm.allocation_models import LaborAllocationBatch
from apps.pm.models import ConfirmationStatus, ExpenseInput, MonthlyFinanceInput, MonthlyMetric, Project, ProjectVersion, SettlementFeedback
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.allocations import current_project_labor_batches
from apps.pm.services.expense_allocation import ExpenseBalanceConflict, get_confirmed_project_expense_shares
from apps.pm.services.month_results import (
    _latest_confirmed, _month_end, confirm_month_result, month_result_review_payload, month_result_source_reviews,
    record_month_result,
)
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, _today, preview_endpoint,
)


AMOUNTS = (
    "recognized_income_amount", "business_cost", "labor_cost", "management_cost", "sales_expense", "total_cost", "profit_amount",
)
REFERENCES = ("finance_input_id", "allocation_batch_id", "current_month_metric_id", "previous_month_metric_id", "supersedes_id")
SOURCE_REFERENCES = {
    MonthResultSource.Kind.TERMS: ("terms_id", "terms__revision_no"),
    MonthResultSource.Kind.SETTLEMENT: ("settlement_feedback_id", "settlement_feedback__revision_no"),
    MonthResultSource.Kind.MONTHLY_FINANCE: ("monthly_finance_input_id", "monthly_finance_input__revision_no"),
    MonthResultSource.Kind.EXPENSE: ("expense_input_id", "expense_input__revision_no"),
    MonthResultSource.Kind.SHARED_EXPENSE: ("expense_allocation_id", "expense_allocation__revision_no"),
    MonthResultSource.Kind.LABOR: ("labor_allocation_id", "labor_allocation__source__batch__revision_no"),
}


def _options(records, label):
    return [{"id": row.id, "label": label(row), "revision_no": row.revision_no} for row in records[:MAX_ROWS]]


def _payload(row, review_reasons, current_confirmed_id):
    shared = [{
        "expense_allocation_id": line["expense_allocation_id"], "expense_key": line["basis_snapshot"]["expense_key"],
        "revision_no": line["basis_snapshot"]["allocation_revision"], "amount": line["used_amount"],
        "component_code": line["component_code"],
    } for line in row.calculation_snapshot.get("sources", []) if line.get("expense_allocation_id") is not None]
    return {
        "id": row.id, "revision_no": row.revision_no, "status_code": row.status_code,
        "is_current_confirmed": row.id == current_confirmed_id,
        "result_basis_code": row.result_basis_code, "incomplete_reason": row.incomplete_reason,
        "source_count": row.source_count, "inputs": row.calculation_snapshot["inputs"],
        **month_result_review_payload(row, review_reasons),
        "shared_expense_evidence": shared,
        **{name: _decimal_text(getattr(row, name)) for name in AMOUNTS},
    }


def _project_context(request):
    query = _query(request, {"project_id", "period_month"})
    today = _today()
    month = _date(query["period_month"]) if "period_month" in query else today.replace(day=1)
    if month.day != 1:
        raise PreviewRequestError(400)
    end = _month_end(month)
    result = {
        "period_month": month, "project_versions": [], "settlements": [], "expenses": [], "finance_inputs": [],
        "allocations": [], "shared_expenses": [], "current_metrics": [], "previous_metrics": [], "results": [],
    }
    if "project_id" not in query:
        return JsonResponse(result)
    try:
        project_id = _id(int(query["project_id"]))
    except ValueError:
        raise PreviewRequestError(400) from None
    if not Project.objects.filter(pk=project_id).exists():
        raise PreviewRequestError(404)
    zone = timezone.get_default_timezone()
    first = datetime.combine(month, time.min, tzinfo=zone)
    stop = datetime.combine(end, time.min, tzinfo=zone)
    versions = ProjectVersion.objects.filter(project_id=project_id, effective_from_at__lt=stop).filter(
        Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=first),
    ).order_by("-revision_no")
    result["project_versions"] = _options(versions, lambda row: f"V{row.revision_no} · {row.department_name_snapshot}")
    settlements = _latest_confirmed(
        SettlementFeedback, ("feedback_key",), project_id=project_id, business_period_month=month,
        feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT, recognized_income_amount__isnull=False,
    ).order_by("id")
    result["settlements"] = _options(settlements, lambda row: f"{row.financial_record_key} · ¥{row.recognized_income_amount}")
    expenses = _latest_confirmed(
        ExpenseInput, ("expense_key",), project_id=project_id, period_month=month, assignment_code=ExpenseInput.Assignment.DIRECT,
    ).order_by("id")
    result["expenses"] = _options(expenses, lambda row: f"{row.source_record_key} · {row.get_expense_category_code_display()} · ¥{row.amount}")
    shared = get_confirmed_project_expense_shares(project_id=project_id, period_month=month)
    result["shared_expenses"] = [{
        "id": plan.pk, "label": f"{plan.expense_input.expense_key} · 分摊 V{plan.revision_no} · ¥{share['amount']}",
        "amount": share["amount"], "expense_key": plan.expense_input.expense_key, "revision_no": plan.revision_no,
    } for plan, share in list(shared.values())[:MAX_ROWS]]
    finance = _latest_confirmed(MonthlyFinanceInput, ("project_id", "period_month"), project_id=project_id, period_month=month).order_by("id")
    result["finance_inputs"] = _options(finance, lambda row: f"{row.source_record_key} · V{row.revision_no}")
    batches = current_project_labor_batches(
        LaborAllocationBatch.objects.filter(period_month=month), project_id,
    ).order_by("-revision_no", "id")
    result["allocations"] = _options(batches, lambda row: f"{row.batch_code} · V{row.revision_no}")
    metrics = _latest_confirmed(MonthlyMetric, ("project_id", "period_month"), project_id=project_id).order_by("-revision_no")
    metric_label = lambda row: f"{row.period_month:%Y-%m} · V{row.revision_no}"
    result["current_metrics"] = _options(metrics.filter(period_month=month), metric_label)
    if month.year > 1 or month.month > 1:
        result["previous_metrics"] = _options(metrics.filter(period_month=(month - timedelta(days=1)).replace(day=1)), metric_label)
    results = MonthResult.objects.filter(project_id=project_id, period_month=month).annotate(source_count=Count("sources")).order_by("-revision_no")
    records = list(results[:MAX_ROWS])
    current_confirmed_id = results.filter(status_code=ConfirmationStatus.CONFIRMED).values_list("pk", flat=True).first()
    reviews = month_result_source_reviews([row.pk for row in records])
    result["results"] = [_payload(row, reviews.get(row.pk, []), current_confirmed_id) for row in records]
    return JsonResponse(result)


def _array(data, field):
    value = data.get(field, [])
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise PreviewRequestError(400)
    return value


@preview_endpoint("GET", "POST")
def month_results(request):
    if request.method == "GET":
        return _project_context(request)
    _query(request, set())
    data = _body(request, {"project_id", "period_month", "project_version_id"}, {
        *REFERENCES, "settlement_feedback_ids", "expense_sources", "shared_expense_sources", "complete_cost_components",
        "include_sales_expense", "correction_reason",
    })
    expenses = _array(data, "expense_sources")
    if any(not isinstance(row, dict) or set(row) != {"expense_input_id", "component_code"} for row in expenses):
        raise PreviewRequestError(400)
    shared = _array(data, "shared_expense_sources")
    if any(not isinstance(row, dict) or set(row) != {"expense_allocation_id", "component_code"} for row in shared):
        raise PreviewRequestError(400)
    result = record_month_result(
        project_id=_id(data["project_id"]), project_version_id=_id(data["project_version_id"]),
        period_month=_date(data["period_month"]),
        settlement_feedback_ids=[_id(value) for value in _array(data, "settlement_feedback_ids")],
        expense_sources=[{"expense_input_id": _id(row["expense_input_id"]), "component_code": _text(row["component_code"], 32)} for row in expenses],
        shared_expense_sources=[
            {"expense_allocation_id": _id(row["expense_allocation_id"]), "component_code": _text(row["component_code"], 32)} for row in shared
        ],
        complete_cost_components=[_text(value, 32) for value in _array(data, "complete_cost_components")],
        include_sales_expense=data.get("include_sales_expense"),
        correction_reason=_text(data["correction_reason"], 4000) if "correction_reason" in data else None,
        **{field: _id(data[field]) for field in REFERENCES if field in data},
    )
    return JsonResponse({"id": result.id, "status_code": result.status_code, "revision_no": result.revision_no}, status=201)


@preview_endpoint("POST")
def confirm(request, result_id):
    _query(request, set())
    data = _body(request, {"project_id"})
    if not MonthResult.objects.filter(pk=_id(result_id), project_id=_id(data["project_id"])).exists():
        raise PreviewRequestError(404)
    try:
        result = confirm_month_result(result_id)
    except ExpenseBalanceConflict:
        return JsonResponse({"code": "invalid_request"}, status=409)
    return JsonResponse({"id": result.id, "status_code": result.status_code, "revision_no": result.revision_no})


@preview_endpoint("GET")
def snapshot(request, result_id):
    """仅按所选品牌和物理主键返回一版确认月结的冻结依据。"""
    query = _query(request, {"project_id"})
    raw = query.get("project_id", "")
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
        raise PreviewRequestError(400)
    project_id = _id(int(raw))
    result = MonthResult.objects.filter(
        pk=_id(result_id), project_id=project_id, status_code=ConfirmationStatus.CONFIRMED,
    ).annotate(source_count=Count("sources")).first()
    if result is None:
        raise PreviewRequestError(404)
    current = _latest_confirmed(
        MonthResult, ("project_id", "period_month"), project_id=project_id, period_month=result.period_month,
    ).values_list("pk", flat=True).first()
    reviews = month_result_source_reviews([result.pk]).get(result.pk, [])
    payload = _payload(result, reviews, current)
    fields = {field for reference in SOURCE_REFERENCES.values() for field in reference}
    sources = result.sources.order_by("line_no").values("id", "line_no", "source_kind_code", "component_code", "used_amount", *sorted(fields))
    lines = []
    for line in sources[:MAX_ROWS]:
        source_id, version = SOURCE_REFERENCES[line["source_kind_code"]]
        lines.append({
            "id": line["id"], "line_no": line["line_no"], "source_kind_code": line["source_kind_code"],
            "component_code": line["component_code"], "source_id": line[source_id], "source_revision_no": line[version],
            "used_amount": None if line["source_kind_code"] == MonthResultSource.Kind.LABOR else _decimal_text(line["used_amount"]),
        })
    return JsonResponse({
        **payload, "project_id": result.project_id, "period_month": result.period_month, "project_version_id": result.project_version_id,
        "income_basis_code": result.income_basis_code, "selected_income_amount": _decimal_text(result.selected_income_amount),
        "sources": lines, "sources_total_count": result.source_count,
    })


urlpatterns = [
    path("api/preview/month-results/", month_results),
    path("api/preview/month-results/<int:result_id>/confirm/", confirm),
    path("api/preview/month-results/<int:result_id>/snapshot/", snapshot),
]
