"""核对品牌财务反馈的原始版本和明确登记的关联单号。"""

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Case, Exists, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Collate
from django.utils import timezone

from apps.pm.finance_input_models import MonthlyFinanceInput, SettlementFeedback
from apps.pm.models import ConfirmationStatus, Project
from apps.pm.services.finance_inputs import _month, with_current_settlement_feedback


MONTH_FIELDS = {"BUSINESS": "business_period_month", "SETTLEMENT": "settlement_period_month"}
LINK_STATES = {"NOT_REQUIRED", "UNLINKED", "MATCHED", "MISSING", "AMBIGUOUS"}
PAGE_SIZE = 25
AMOUNTS = ("recognized_income_amount", "settlement_amount", "invoice_amount", "collection_amount", "tax_amount")


def _with_links(queryset):
    # 单号是标识。MySQL 的数据库默认排序可能视大小写或不同重音为同一文本。
    collation = "utf8mb4_0900_bin" if connection.vendor == "mysql" else "BINARY"
    candidates = with_current_settlement_feedback(SettlementFeedback.objects.filter(project_id=OuterRef("project_id"))).alias(
        document_key=Collate("financial_record_key", collation),
    ).filter(document_key=OuterRef("related_financial_record_key")).exclude(feedback_key=OuterRef("feedback_key")).order_by("pk")
    return queryset.annotate(
        matched_id=Subquery(candidates.values("pk")[:1]), ambiguous_id=Subquery(candidates.values("pk")[1:2]),
    ).annotate(link_status=Case(
        When(Q(related_financial_record_key__isnull=True) | Q(related_financial_record_key=""), then=Case(
            When(feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT, then=Value("NOT_REQUIRED")), default=Value("UNLINKED"),
        )),
        When(Q(related_financial_record_key=Collate("financial_record_key", collation)) | Q(matched_id__isnull=True), then=Value("MISSING")),
        When(ambiguous_id__isnull=False, then=Value("AMBIGUOUS")), default=Value("MATCHED"),
    ))


def _reference(row):
    return {key: getattr(row, key) for key in (
        "id", "revision_no", "feedback_kind_code", "financial_record_key", "business_period_month", "settlement_period_month",
    )}


def _item(row, matches, *, is_current=True):
    match = matches.get(row.matched_id) if row.link_status == "MATCHED" else None
    return {
        **_reference(row), "related_financial_record_key": row.related_financial_record_key,
        "status_code": row.status_code, "is_current": is_current,
        "occurred_at": timezone.localtime(row.occurred_at).isoformat(), "link_status": row.link_status,
        "linked_feedback": _reference(match) if match else None,
        **{field: getattr(row, field) for field in AMOUNTS},
    }


def _expected_collection(project_id, period_month):
    row = MonthlyFinanceInput.objects.filter(
        project_id=project_id, period_month=period_month, status_code=ConfirmationStatus.CONFIRMED,
    ).order_by("-revision_no").values("id", "revision_no", "expected_collection_on").first()
    return row if row and row["expected_collection_on"] is not None else None


def get_collection_review(*, project_id, period_month, month_basis="BUSINESS", kind=None, link_status=None, page=1):
    """月份筛选只限制当前反馈列表，显式关联可跨月复核。"""
    month = _month(period_month, "period_month")
    if month_basis not in MONTH_FIELDS or (kind is not None and kind not in SettlementFeedback.Kind.values) or (
        link_status is not None and link_status not in LINK_STATES
    ):
        raise ValidationError("请选择有效的月份口径、反馈类型和关联状态。")
    if type(page) is not int or not 1 <= page <= 2**31 - 1:
        raise ValidationError("请选择有效页码。")
    if not Project.objects.filter(pk=project_id).exists():
        return None
    rows = with_current_settlement_feedback(SettlementFeedback.objects.filter(project_id=project_id, **{MONTH_FIELDS[month_basis]: month}))
    if kind is not None:
        rows = rows.filter(feedback_kind_code=kind)
    rows = _with_links(rows)
    if link_status is not None:
        rows = rows.filter(link_status=link_status)
    total = rows.count()
    start = (page - 1) * PAGE_SIZE
    selected = list(rows.order_by("-occurred_at", "-pk")[start:start + PAGE_SIZE]) if start < total else []
    matches = SettlementFeedback.objects.in_bulk({row.matched_id for row in selected if row.link_status == "MATCHED"})
    return {
        "project_id": project_id, "period_month": month, "month_basis": month_basis,
        "total_count": total, "page": page, "page_size": PAGE_SIZE,
        "expected_collection": _expected_collection(project_id, month) if month_basis == "BUSINESS" else None,
        "items": [_item(row, matches) for row in selected],
    }


def get_collection_review_detail(*, project_id, feedback_id, history_page=1):
    """返回确切已确认反馈及同链版本，关联只显示所存单号的当前核对结果。"""
    if type(history_page) is not int or not 1 <= history_page <= 2**31 - 1:
        raise ValidationError("请选择有效的历史页码。")
    rows = SettlementFeedback.objects.filter(project_id=project_id)
    row = _with_links(rows.filter(status_code=ConfirmationStatus.CONFIRMED)).filter(pk=feedback_id).first()
    if row is None:
        return None
    versions = rows.filter(feedback_key=row.feedback_key, status_code=ConfirmationStatus.CONFIRMED)
    newest = versions.order_by("-revision_no").values_list("id", flat=True).first()
    total = versions.count()
    start = (history_page - 1) * PAGE_SIZE
    history = versions.order_by("-revision_no")[start:start + PAGE_SIZE] if start < total else []
    matches = SettlementFeedback.objects.in_bulk([row.matched_id]) if row.link_status == "MATCHED" else {}
    return {
        **_item(row, matches, is_current=row.pk == newest), "project_id": project_id,
        **{key: getattr(row, key) for key in (
            "source_system_code", "source_record_key", "source_version_key", "source_line_key", "source_reference",
            "correction_reason", "supersedes_id",
        )},
        "history": [{**_reference(version), "is_current": version.pk == newest} for version in history],
        "history_total_count": total, "history_page": history_page, "history_page_size": PAGE_SIZE,
    }
