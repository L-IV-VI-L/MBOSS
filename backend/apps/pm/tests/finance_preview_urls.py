"""只供隔离预览登记、查看和确认财务来源及违规事实。"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.db.models import Exists, OuterRef
from django.http import JsonResponse
from django.urls import include, path
from django.utils import timezone

from apps.org.models import Department
from apps.pm.finance_input_models import ExpenseInput, MonthlyFinanceInput, ProjectRevenueEstimate, SettlementFeedback
from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession, Project, ProjectMember
from apps.pm.services.finance_inputs import (
    confirm_expense_input, confirm_monthly_finance_input, confirm_settlement_feedback,
    record_expense_input, record_monthly_finance_input, record_settlement_feedback,
)
from apps.pm.services.revenue_estimates import (
    calculate_project_revenue_estimate, confirm_project_revenue_estimate, get_project_penalty_estimate_review,
    get_revenue_estimate_context, record_project_revenue_estimate,
)
from apps.pm.services.violations import confirm_violation, confirm_violation_party, record_violation, record_violation_party
from apps.pm.tests.business_preview_urls import (
    MAX_ROWS, PreviewRequestError, _body, _date, _decimal_text, _id, _query, _text, _today, preview_endpoint,
)
from apps.pm.tests.collection_review_preview_urls import _identifier
from apps.pm.tests.expense_allocation_preview_urls import urlpatterns as expense_allocation_urls
from apps.pm.tests.schedule_preview_urls import _local_datetime
from apps.pm.violations_models import Violation, ViolationParty


@dataclass(frozen=True)
class SourceEndpoint:
    """每个入口的来源服务和允许读写字段。"""

    model: type
    record: object
    confirm: object
    required: tuple[str, ...]
    optional: tuple[str, ...]


SOURCE_REQUIRED = ("source_record_key", "source_version_key")
SOURCE_OPTIONAL = ("source_reference",)
CORRECTION = ("supersedes_id", "correction_reason")
ENDPOINTS = {
    "settlements": SourceEndpoint(
        SettlementFeedback, record_settlement_feedback, confirm_settlement_feedback,
        (*SOURCE_REQUIRED, "project_id", "feedback_key", "business_period_month", "settlement_period_month",
         "feedback_kind_code", "financial_record_key", "occurred_at"),
        (*SOURCE_OPTIONAL, "related_financial_record_key", "recognized_income_amount", "settlement_amount",
         "invoice_amount", "collection_amount", "tax_amount"),
    ),
    "monthly-inputs": SourceEndpoint(
        MonthlyFinanceInput, record_monthly_finance_input, confirm_monthly_finance_input,
        (*SOURCE_REQUIRED, "project_id", "period_month"),
        (*SOURCE_OPTIONAL, "source_line_key", "expected_collection_on", "project_penalty", "base_cost", "expense_rate", "sales_expense", "input_note"),
    ),
    "expenses": SourceEndpoint(
        ExpenseInput, record_expense_input, confirm_expense_input,
        (*SOURCE_REQUIRED, "expense_key", "period_month", "expense_category_code", "amount", "assignment_code"),
        (*SOURCE_OPTIONAL, "project_id", "department_id", "allocation_basis", "allocation_rule_version"),
    ),
    "violations": SourceEndpoint(
        Violation, record_violation, confirm_violation,
        (*SOURCE_REQUIRED, "project_id", "occurred_at", "level_code"),
        (*SOURCE_OPTIONAL, "session_id", "description", "assessment_point", "action_code", "stop_duration_minutes",
         "restriction_ends_at", "treatment_note"),
    ),
    "parties": SourceEndpoint(
        ViolationParty, record_violation_party, confirm_violation_party,
        ("violation_id", "employee_id", "responsibility_code", "hr_effect_code"),
        ("member_id", "live_participant_id", "responsibility_note", "proposed_deduction_amount", "performance_cancel_scope"),
    ),
}

TEXT_LIMITS = {
    "source_record_key": 128, "source_version_key": 64, "source_line_key": 64, "source_reference": 255,
    "feedback_key": 128, "financial_record_key": 128, "related_financial_record_key": 128,
    "expense_key": 128, "allocation_rule_version": 64, "assessment_point": 128,
    "description": 4000, "input_note": 4000, "allocation_basis": 4000, "treatment_note": 4000,
    "responsibility_note": 4000, "performance_cancel_scope": 4000, "correction_reason": 4000,
}


def _choice_list(choices):
    return [{"value": value, "label": label} for value, label in choices]


def _local_time(value):
    return timezone.localtime(value, timezone.get_default_timezone()).isoformat(timespec="seconds")[:19]


def _input(name, value):
    if name.endswith("_id"):
        return _id(value)
    if name.endswith("_month") or name.endswith("_on"):
        return _date(value)
    if name.endswith("_at"):
        return _local_datetime(value)
    if name == "stop_duration_minutes":
        if type(value) is not int or not 0 <= value < 2**31:
            raise PreviewRequestError(400)
        return value
    return _text(value, TEXT_LIMITS.get(name, 48))


def _output(value):
    if isinstance(value, datetime):
        return _local_time(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return _decimal_text(value)
    return value


def _context_record(record, source):
    if source.model is ViolationParty:
        return record.violation.project, record.employee.full_name, record.get_responsibility_code_display()
    if source.model is SettlementFeedback:
        return record.project, record.financial_record_key, record.get_feedback_kind_code_display()
    if source.model is ExpenseInput:
        return record.project, record.expense_key, f"{record.get_expense_category_code_display()} · {record.get_assignment_code_display()}"
    if source.model is Violation:
        return record.project, record.description or record.source_reference or record.source_record_key, record.get_level_code_display()
    return record.project, record.period_month.strftime("%Y-%m"), "月度财务输入"


def _payload(record, source):
    project, label, category = _context_record(record, source)
    fields = {name: _output(getattr(record, name)) for name in (*source.required, *source.optional)}
    return {"id": record.pk, "label": label, "category": category, "status_code": record.status_code,
            "revision_no": record.revision_no, "supersedes_id": record.supersedes_id,
            "project_name": project.name if project else None, "fields": fields}


@preview_endpoint("GET")
def options(request):
    _query(request, set())
    from apps.pm.services.business_days import active_live_sessions
    from apps.pm.services.live_fact_versions import with_current_live_participants

    sessions = active_live_sessions(LiveSession.objects.all()).select_related("project_room__room")
    members = ProjectMember.objects.filter(status_code=ConfirmationStatus.CONFIRMED).select_related("employee", "project_room__room")
    participants = with_current_live_participants(LiveParticipant.objects.all()).select_related("session__project_room", "employee")
    violations = Violation.objects.filter(status_code=ConfirmationStatus.CONFIRMED).exclude(
        pk__in=Violation.objects.filter(status_code=ConfirmationStatus.CONFIRMED, supersedes__isnull=False).values("supersedes_id"),
    )
    return JsonResponse({
        "today": _today(),
        "projects": list(Project.objects.order_by("name", "id").values("id", "name", "project_code")[:MAX_ROWS]),
        "departments": list(Department.objects.order_by("name", "id").values("id", "name")[:MAX_ROWS]),
        "sessions": [{"id": row.pk, "project_id": row.project_room.project_id, "room_id": row.project_room_id,
                      "label": f"{row.project_room.room.name} · {_local_time(row.actual_start_at).replace('T', ' ')}"}
                     for row in sessions.order_by("-actual_start_at", "-id")[:MAX_ROWS]],
        "members": [{"id": row.pk, "project_id": row.project_id, "room_id": row.project_room_id, "employee_id": row.employee_id,
                     "label": (f"{row.employee.full_name} · {row.role_name_snapshot} · "
                               f"{row.project_room.room.name if row.project_room_id else '品牌项目'} · "
                               f"{row.valid_from} 至 {row.valid_to or '当前'}")}
                    for row in members.order_by("employee__full_name", "id")[:MAX_ROWS]],
        "participants": [{"id": row.pk, "session_id": row.session_id, "employee_id": row.employee_id,
                          "label": f"{row.employee.full_name} · {_local_time(row.joined_at).replace('T', ' ')}"}
                         for row in participants.order_by("-joined_at", "-id")[:MAX_ROWS]],
        "violations": [{"id": row.pk, "project_id": row.project_id, "session_id": row.session_id,
                        "label": f"{row.get_level_code_display()} · {row.description or row.source_record_key}"}
                       for row in violations.order_by("-occurred_at", "-id")[:MAX_ROWS]],
        "feedback_kinds": _choice_list(SettlementFeedback.Kind.choices),
        "expense_categories": _choice_list(ExpenseInput.Category.choices),
        "expense_assignments": _choice_list(ExpenseInput.Assignment.choices),
        "violation_levels": _choice_list(Violation.Level.choices),
        "violation_actions": _choice_list(Violation.Action.choices),
        "responsibilities": _choice_list(ViolationParty.Responsibility.choices),
        "hr_effects": _choice_list(ViolationParty.HREffect.choices),
    })


@preview_endpoint("GET", "POST")
def records(request, section):
    source = ENDPOINTS[section]
    if request.method == "GET":
        _query(request, set())
        relations = ("violation__project", "employee") if source.model is ViolationParty else ("project",)
        rows = source.model.objects.select_related(*relations).order_by("-id")[:MAX_ROWS]
        return JsonResponse({"items": [_payload(record, source) for record in rows]})
    _query(request, set())
    data = _body(request, set(source.required), {*source.optional, *CORRECTION})
    record = source.record(**{key: _input(key, value) for key, value in data.items()})
    return JsonResponse(_payload(record, source), status=201)


@preview_endpoint("POST")
def confirm(request, section, record_id):
    _query(request, set())
    _body(request, set())
    source = ENDPOINTS[section]
    return JsonResponse(_payload(source.confirm(_id(record_id)), source))


@preview_endpoint("GET")
def project_receipts(request):
    """财务登记页按项目回查所有到账版本和待确认草稿，独立于应收清单。"""
    query = _query(request, {"project_id", "page"})
    project_id = _identifier(query.get("project_id", ""))
    page_number = _identifier(query.get("page", "1"))
    if not Project.objects.filter(pk=project_id).exists():
        raise PreviewRequestError(404)
    # 新草稿阻止旧草稿确认，只有新的确认版本才替代旧确认凭据。
    later = SettlementFeedback.objects.filter(feedback_key=OuterRef("feedback_key"), revision_no__gt=OuterRef("revision_no"))
    rows = SettlementFeedback.objects.filter(project_id=project_id, feedback_kind_code=SettlementFeedback.Kind.COLLECTION).annotate(
        has_later=Exists(later), has_later_confirmed=Exists(later.filter(status_code=ConfirmationStatus.CONFIRMED)),
    )
    total = rows.count()
    page_size = 20
    start = (page_number - 1) * page_size
    selected = rows.order_by("-id")[start:start + page_size] if start < total else []
    return JsonResponse({"total_count": total, "page_size": page_size, "items": [
        {"id": row.id, "financial_record_key": row.financial_record_key, "revision_no": row.revision_no,
         "status_code": row.status_code, "collection_amount": _decimal_text(row.collection_amount),
         "can_confirm": row.status_code == ConfirmationStatus.DRAFT and not row.has_later,
         "is_effective": row.status_code == ConfirmationStatus.CONFIRMED and not row.has_later_confirmed,
         "occurred_at": _local_time(row.occurred_at), "business_period_month": row.business_period_month,
         "settlement_period_month": row.settlement_period_month}
        for row in selected
    ]})


def _estimate_summary(record):
    return {
        "id": record.pk, "revision_no": record.revision_no, "supersedes_id": record.supersedes_id,
        "status_code": record.status_code, "estimated_amount": _decimal_text(record.estimated_amount),
        "segment_count": len(record.calculation_snapshot["segments"]), "is_latest": not hasattr(record, "successor"),
        "correction_reason": record.correction_reason, "confirmed_at": _output(record.confirmed_at),
    }


def _estimate_project(query):
    try:
        return _id(int(query["project_id"]))
    except (KeyError, ValueError):
        raise PreviewRequestError(400) from None


def _estimate_input(payload):
    return {
        "project_id": _id(payload["project_id"]), "period_month": _date(payload["period_month"]),
        "layout_token": _text(payload["layout_token"], 64), "inputs": payload["inputs"],
    }


ESTIMATE_FIELDS = {"project_id", "period_month", "layout_token", "inputs"}


@preview_endpoint("GET", "POST")
def revenue_estimates(request):
    """查询分段及历史，或将本次依据保存为一版预估。"""
    if request.method == "GET":
        query = _query(request, {"project_id", "period_month"})
        project_id = _estimate_project(query)
        period_month = _date(query.get("period_month"))
        context = get_revenue_estimate_context(project_id=project_id, period_month=period_month)
        rows = ProjectRevenueEstimate.objects.filter(project_id=project_id, period_month=period_month)
        rows = rows.select_related("successor").order_by("-revision_no")[:50]
        return JsonResponse({**context, "items": [_estimate_summary(row) for row in rows]})
    _query(request, set())
    data = _body(request, {*ESTIMATE_FIELDS, "request_key"}, {"supersedes_id", "correction_reason"})
    record = record_project_revenue_estimate(
        **_estimate_input(data), request_key=_text(data["request_key"], 64),
        supersedes_id=_id(data["supersedes_id"]) if "supersedes_id" in data else None,
        correction_reason=_text(data["correction_reason"], 255) if "correction_reason" in data else None,
    )
    return JsonResponse(_estimate_summary(record), status=201)


@preview_endpoint("POST")
def estimate_trial(request):
    _query(request, set())
    return JsonResponse(calculate_project_revenue_estimate(**_estimate_input(_body(request, ESTIMATE_FIELDS))))


@preview_endpoint("GET")
def estimate_detail(request, estimate_id):
    query = _query(request, {"project_id"})
    record = ProjectRevenueEstimate.objects.filter(pk=_id(estimate_id), project_id=_estimate_project(query)).first()
    if record is None:
        raise PreviewRequestError(404)
    return JsonResponse({**_estimate_summary(record), "snapshot": record.calculation_snapshot})


@preview_endpoint("POST")
def estimate_confirm(request, estimate_id):
    _query(request, set())
    data = _body(request, {"project_id"})
    record = confirm_project_revenue_estimate(project_id=_id(data["project_id"]), estimate_id=_id(estimate_id))
    return JsonResponse(_estimate_summary(record))


@preview_endpoint("GET")
def estimate_penalty_review(request, estimate_id):
    query = _query(request, {"project_id"})
    try:
        review = get_project_penalty_estimate_review(project_id=_estimate_project(query), estimate_id=_id(estimate_id))
    except (Project.DoesNotExist, ProjectRevenueEstimate.DoesNotExist):
        raise PreviewRequestError(404) from None
    return JsonResponse(review)


urlpatterns = [
    path("", include("apps.pm.tests.collection_review_preview_urls")),
    *expense_allocation_urls,
    path("api/preview/finance-sources/options/", options),
    path("api/preview/finance-sources/project-receipts/", project_receipts),
    path("api/preview/finance-sources/revenue-estimates/", revenue_estimates),
    path("api/preview/finance-sources/revenue-estimates/calculate/", estimate_trial),
    path("api/preview/finance-sources/revenue-estimates/<int:estimate_id>/", estimate_detail),
    path("api/preview/finance-sources/revenue-estimates/<int:estimate_id>/confirm/", estimate_confirm),
    path("api/preview/finance-sources/revenue-estimates/<int:estimate_id>/penalty-review/", estimate_penalty_review),
]
for section in ENDPOINTS:
    urlpatterns.extend([
        path(f"api/preview/finance-sources/{section}/", records, {"section": section}),
        path(f"api/preview/finance-sources/{section}/<int:record_id>/confirm/", confirm, {"section": section}),
    ])
