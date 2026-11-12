"""隔离预览的共享费用分摊、未分配余额及历史复核入口。"""

from django.db.models import Exists, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.urls import path

from apps.pm.finance_input_models import ExpenseAllocation, ExpenseInput
from apps.pm.models import ConfirmationStatus
from apps.pm.services.expense_allocation import (
    confirm_expense_allocation, current_shared_expenses, expense_allocation_projects, record_expense_allocation,
)
from apps.pm.tests.business_preview_urls import MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, preview_endpoint


CONFIRMED = ConfirmationStatus.CONFIRMED


def _version_rows():
    chain = ExpenseAllocation.objects.filter(expense_root_id=OuterRef("expense_root_id"), revision_no__gt=OuterRef("revision_no"))
    expenses = ExpenseInput.objects.filter(expense_key=OuterRef("expense_root__expense_key"), status_code=CONFIRMED)
    return ExpenseAllocation.objects.select_related("expense_root", "expense_input").annotate(
        has_successor=Exists(chain), has_confirmed_successor=Exists(chain.filter(status_code=CONFIRMED)),
        current_expense_id=Subquery(expenses.order_by("-revision_no").values("pk")[:1]),
    )


def _payload(row):
    source_changed = row.current_expense_id != row.expense_input_id
    return {
        "id": row.pk, "expense_input_id": row.expense_input_id, "expense_revision_no": row.expense_input.revision_no,
        "expense_key": row.expense_root.expense_key, "period_month": row.period_month, "revision_no": row.revision_no,
        "supersedes_id": row.supersedes_id, "status_code": row.status_code,
        "source_amount": _decimal_text(row.source_amount), "allocated_amount": _decimal_text(row.allocated_amount),
        "unallocated_amount": _decimal_text(row.unallocated_amount), "basis": row.basis, "shares": row.shares_snapshot,
        "is_latest": not row.has_successor, "is_current": row.status_code == CONFIRMED and not row.has_confirmed_successor and not source_changed,
        "requires_review": source_changed and not row.has_confirmed_successor, "correction_reason": row.correction_reason,
    }


@preview_endpoint("GET", "POST")
def shared_expenses(request):
    if request.method == "GET":
        query = _query(request, {"period_month"})
        month = _date(query.get("period_month"))
        if month.day != 1:
            raise PreviewRequestError(400)
        current = current_shared_expenses(month)
        latest_plan = ExpenseAllocation.objects.filter(expense_root__expense_key=OuterRef("expense_key")).order_by("-revision_no")
        choices = current.annotate(latest_allocation_id=Subquery(latest_plan.values("pk")[:1])).order_by("expense_key", "pk")
        history = _version_rows().filter(
            Q(period_month=month) | Q(expense_root__expense_key__in=Subquery(current.values("expense_key"))),
        ).order_by("-id")
        return JsonResponse({
            "expense_options": [{
                "id": row.pk, "label": f"{row.expense_key} · {row.get_expense_category_code_display()} · V{row.revision_no} · ¥{row.amount}",
                "expense_key": row.expense_key, "revision_no": row.revision_no, "amount": _decimal_text(row.amount),
                "latest_allocation_id": row.latest_allocation_id,
            } for row in choices[:MAX_ROWS]],
            "project_options": [{"id": row.pk, "label": f"{row.name} · {row.project_code}"}
                                for row in expense_allocation_projects(month).order_by("name", "pk")[:MAX_ROWS]],
            "items": [_payload(row) for row in history[:MAX_ROWS]],
        })
    _query(request, set())
    data = _body(request, {"expense_input_id", "request_key", "basis", "shares"}, {"supersedes_id", "correction_reason"})
    shares = data["shares"]
    if not isinstance(shares, list) or len(shares) > MAX_ROWS or any(
        not isinstance(row, dict) or set(row) != {"project_id", "amount"} for row in shares
    ):
        raise PreviewRequestError(400)
    record = record_expense_allocation(
        expense_input_id=_id(data["expense_input_id"]), request_key=_text(data["request_key"], 64), basis=_text(data["basis"], 4000),
        shares=[{"project_id": _id(row["project_id"]), "amount": _text(row["amount"], 32)} for row in shares],
        supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
        correction_reason=_text(data["correction_reason"], 4000) if "correction_reason" in data else None,
    )
    return JsonResponse(_payload(_version_rows().get(pk=record.pk)), status=201)


@preview_endpoint("POST")
def confirm(request, allocation_id):
    _query(request, set())
    _body(request, set())
    record = confirm_expense_allocation(_id(allocation_id))
    return JsonResponse(_payload(_version_rows().get(pk=record.pk)))


urlpatterns = [
    path("api/preview/shared-expenses/", shared_expenses),
    path("api/preview/shared-expenses/<int:allocation_id>/confirm/", confirm),
]
