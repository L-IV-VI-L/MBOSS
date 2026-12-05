"""登记项目财务来源，确认事实及修订版本。"""

from calendar import monthrange
from datetime import date, datetime, time
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.org.models import Department
from apps.pm.finance_input_models import ExpenseInput, MonthlyFinanceInput, SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.metrics import CONFIRMED, DRAFT, INCOMPLETE, _digest, _next_revision, _optional_text, _require_latest, _time
from apps.pm.services.operations import _decimal, _get, _mark_confirmed, _project_lock, _required_text, _validate_times


SETTLEMENT_FIELDS = {
    SettlementFeedback.Kind.SETTLEMENT: ("recognized_income_amount", "settlement_amount", "net_settlement_amount"),
    SettlementFeedback.Kind.INVOICE: ("invoice_amount",),
    SettlementFeedback.Kind.COLLECTION: ("collection_amount",),
    SettlementFeedback.Kind.REFUND: ("collection_amount",),
}


def original_month_inputs(rows, *, includes_cost_entry):
    """手工改回款日仅复制金额。登记主营成本时也复制了原有销售费用和扣罚。"""
    inherited = Q(source_record_key__startswith="COLLECTION-DATE-")
    if not includes_cost_entry:
        inherited |= Q(source_line_key="BUSINESS_COST")
    return rows.exclude(Q(source_system_code="WORKBENCH") & inherited)


def original_month_input(record, *, includes_cost_entry):
    if record is None or record.source_system_code != "WORKBENCH":
        return record
    if not record.source_record_key.startswith("COLLECTION-DATE-") and (includes_cost_entry or record.source_line_key != "BUSINESS_COST"):
        return record
    same_month = MonthlyFinanceInput.objects.filter(project_id=record.project_id, period_month=record.period_month,
        status_code=CONFIRMED, revision_no__lte=record.revision_no)
    return original_month_inputs(same_month, includes_cost_entry=includes_cost_entry).order_by("-revision_no").first()


def with_current_settlement_feedback(queryset):
    """保留每条反馈链当前已确认的版本，更正草稿不替代原结论。"""
    newer = SettlementFeedback.objects.filter(
        feedback_key=OuterRef("feedback_key"), revision_no__gt=OuterRef("revision_no"), status_code=CONFIRMED,
    )
    return queryset.filter(status_code=CONFIRMED).filter(~Exists(newer))


def settlement_month_bounds(month):
    """按北京时间的实际结款时刻划入自然月，保留原业务归属月供对账。"""
    zone = timezone.get_default_timezone()
    first = datetime.combine(month.replace(day=1), time.min, tzinfo=zone)
    last = datetime.combine(month.replace(day=monthrange(month.year, month.month)[1]), time.max, tzinfo=zone)
    return first, last


def operating_settlements(queryset, month):
    """项目月结、经营收入和公司报表采用同一份有效结款原单。明确零与缺少金额分开。"""
    return with_current_settlement_feedback(queryset).filter(
        feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT, occurred_at__range=settlement_month_bounds(month))


def _month(value, field):
    if type(value) is not date or value.day != 1:
        raise ValidationError({field: "业务月份须使用该月首日。"})
    return value


def _identity(system, record, version, line):
    return {
        "source_system_code": _required_text(system, "source_system_code", 32).upper(),
        "source_record_key": _required_text(record, "source_record_key", 128),
        "source_version_key": _required_text(version, "source_version_key", 64),
        "source_line_key": _required_text(line, "source_line_key", 64),
    }


def _snapshot(value):
    if isinstance(value, datetime):
        return _time(value)
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if not value.is_zero() else "0"
    return value


def _record(query, identity, details, *, source_reference, source_file_id, supersedes_id, correction_reason,
            actor_id, pending=False, stable_fields=()):
    """同源重送复用原记录，同身份更正追加版本。"""

    model = query.model
    reason = _optional_text(correction_reason, "correction_reason", 4000)
    content = {**details, "source_reference": _optional_text(source_reference, "source_reference", 255),
               "source_file_id": source_file_id, "correction_reason": reason}
    fingerprint = _digest({**{key: _snapshot(value) for key, value in content.items()}, "supersedes_id": supersedes_id})
    existing = model.objects.filter(**identity).first()
    if existing:
        if existing.source_fingerprint != fingerprint:
            raise ValidationError("同一来源版本已登记，内容不同须核对并提交更正版本。")
        return existing
    previous, revision_no = _next_revision(query, supersedes_id, reason)
    if previous and any(getattr(previous, key) != details[key] for key in stable_fields):
        raise ValidationError("更正须保留原业务记录的稳定身份及归属。")
    try:
        with transaction.atomic():
            record, created = model.objects.get_or_create(**identity, defaults={
                **content, "revision_no": revision_no, "supersedes": previous, "source_fingerprint": fingerprint,
                "status_code": INCOMPLETE if pending else DRAFT, "created_by_id": actor_id, "updated_by_id": actor_id,
            })
    except IntegrityError as exc:
        if query.filter(revision_no=revision_no).exists():
            raise ValidationError("该业务身份的版本已登记，请刷新并核对。") from exc
        raise
    if not created and record.source_fingerprint != fingerprint:
        raise ValidationError("同一来源版本已登记，内容不同须核对并提交更正版本。")
    return record


def _confirm(query, record, actor_id):
    if record.status_code == CONFIRMED:
        return record
    if record.status_code != DRAFT:
        raise ValidationError("财务来源缺少可确认的事实。")
    _require_latest(query, record)
    return _mark_confirmed(record, actor_id)


@transaction.atomic
def record_settlement_feedback(*, project_id, feedback_key, business_period_month, settlement_period_month,
                               feedback_kind_code, financial_record_key, occurred_at, source_record_key, source_version_key,
                               recognized_income_amount=None, settlement_amount=None, net_settlement_amount=None, invoice_amount=None,
                               collection_amount=None, tax_amount=None, related_financial_record_key=None,
                               source_system_code="MANUAL", source_line_key="ROOT", source_reference=None, source_file_id=None,
                               supersedes_id=None, correction_reason=None, actor_id=None):
    """保存结算、开票、到账或退款原始事实，按来源四元组全局防重。"""

    _validate_times(occurred_at, None, "occurred_at")
    if not isinstance(feedback_kind_code, str) or feedback_kind_code not in SETTLEMENT_FIELDS:
        raise ValidationError("请选择有效的财务反馈类型。")
    allowed = SETTLEMENT_FIELDS[feedback_kind_code]
    amounts = {
        "recognized_income_amount": _decimal(recognized_income_amount, "recognized_income_amount", 18, 2),
        "settlement_amount": _decimal(settlement_amount, "settlement_amount", 18, 2),
        "net_settlement_amount": _decimal(net_settlement_amount, "net_settlement_amount", 18, 2),
        "invoice_amount": _decimal(invoice_amount, "invoice_amount", 18, 2),
        "collection_amount": _decimal(collection_amount, "collection_amount", 18, 2),
    }
    if any(value is not None and key not in allowed for key, value in amounts.items()):
        raise ValidationError("金额须登记在对应反馈类型的字段。")
    key = _required_text(feedback_key, "feedback_key", 128)
    project = _project_lock(project_id)
    details = {
        "project_id": project.pk, "feedback_key": key,
        "business_period_month": _month(business_period_month, "business_period_month"),
        "settlement_period_month": _month(settlement_period_month, "settlement_period_month"),
        "feedback_kind_code": feedback_kind_code, "occurred_at": occurred_at,
        "financial_record_key": _required_text(financial_record_key, "financial_record_key", 128),
        "related_financial_record_key": _optional_text(related_financial_record_key, "related_financial_record_key", 128),
        "tax_amount": _decimal(tax_amount, "tax_amount", 18, 2), **amounts,
    }
    return _record(
        SettlementFeedback.objects.filter(feedback_key=key),
        _identity(source_system_code, source_record_key, source_version_key, source_line_key), details,
        source_reference=source_reference, source_file_id=source_file_id, supersedes_id=supersedes_id,
        correction_reason=correction_reason, actor_id=actor_id,
        pending=all(amounts[key] is None for key in allowed),
        stable_fields=("project_id", "feedback_kind_code", "financial_record_key"),
    )


@transaction.atomic
def confirm_settlement_feedback(feedback_id, *, actor_id=None):
    """确认当前反馈事实，金额缺失和明确零维持不同状态。"""

    reference = _get(SettlementFeedback.objects.all(), "feedback_id", pk=feedback_id)
    project = _project_lock(reference.project_id)
    cash_kind = reference.feedback_kind_code in (SettlementFeedback.Kind.COLLECTION, SettlementFeedback.Kind.REFUND)
    check_cash = apps.is_installed("apps.finance") and cash_kind and reference.status_code == DRAFT
    if check_cash:
        from apps.finance.services.receivables import check_cash_feedback_confirmation, lock_cash_feedback_origins

        # 项目锁与核销共用，原凭据行按主键加锁以串行化不同归属的重复来源。
        lock_cash_feedback_origins(reference)
    record = _get(SettlementFeedback.objects.select_for_update(), "feedback_id", pk=feedback_id)
    if check_cash and record.status_code == DRAFT:
        check_cash_feedback_confirmation(record)
    if record.status_code == DRAFT:
        # 冻结本次确认时的归属。旧结算的更正沿用原单部门，转部门后仍可按原单追溯。
        original = record.supersedes
        record.confirmed_department_id = (original.confirmed_department_id if original else None) or project.department_id
        record.save(update_fields=["confirmed_department"])
    return _confirm(SettlementFeedback.objects.filter(feedback_key=record.feedback_key), record, actor_id)


@transaction.atomic
def record_monthly_finance_input(*, project_id, period_month, source_record_key, source_version_key,
                                 expected_collection_on=None, project_penalty=None, base_cost=None, expense_rate=None,
                                 sales_expense=None, input_note=None, source_system_code="MANUAL", source_line_key="ROOT",
                                 source_reference=None, source_file_id=None, supersedes_id=None, correction_reason=None,
                                 actor_id=None):
    """登记一版月度来源快照，保留有值、零值及未录入三种状态。"""

    if expected_collection_on is not None and type(expected_collection_on) is not date:
        raise ValidationError("预计回款日期须为业务日期。")
    project = _project_lock(project_id)
    month = _month(period_month, "period_month")
    facts = {
        "expected_collection_on": expected_collection_on,
        "project_penalty": _decimal(project_penalty, "project_penalty", 18, 2),
        "base_cost": _decimal(base_cost, "base_cost", 18, 2),
        "expense_rate": _decimal(expense_rate, "expense_rate", 12, 8),
        "sales_expense": _decimal(sales_expense, "sales_expense", 18, 2),
    }
    details = {"project_id": project.pk, "period_month": month, **facts,
               "input_note": _optional_text(input_note, "input_note", 4000)}
    return _record(
        MonthlyFinanceInput.objects.filter(project=project, period_month=month),
        _identity(source_system_code, source_record_key, source_version_key, source_line_key), details,
        source_reference=source_reference, source_file_id=source_file_id, supersedes_id=supersedes_id,
        correction_reason=correction_reason, actor_id=actor_id, pending=all(value is None for value in facts.values()),
    )


@transaction.atomic
def confirm_monthly_finance_input(input_id, *, actor_id=None):
    """确认当前月度输入版本，缺少的数据继续留空。"""

    reference = _get(MonthlyFinanceInput.objects.only("project_id"), "input_id", pk=input_id)
    _project_lock(reference.project_id)
    record = _get(MonthlyFinanceInput.objects.select_for_update(), "input_id", pk=input_id)
    query = MonthlyFinanceInput.objects.filter(project_id=record.project_id, period_month=record.period_month)
    return _confirm(query, record, actor_id)


@transaction.atomic
def record_expense_input(*, expense_key, period_month, expense_category_code, amount, source_record_key,
                         source_version_key, assignment_code="UNASSIGNED", project_id=None, department_id=None,
                         allocation_basis=None, allocation_rule_version=None, source_system_code="MANUAL",
                         source_line_key="ROOT", source_reference=None, source_file_id=None, supersedes_id=None,
                         correction_reason=None, actor_id=None):
    """登记原始费用，可在后续修订补齐归属并保留旧依据。"""

    key = _required_text(expense_key, "expense_key", 128)
    month = _month(period_month, "period_month")
    if expense_category_code not in ExpenseInput.Category.values or assignment_code not in ExpenseInput.Assignment.values:
        raise ValidationError("请选择已知的费用类别及归属状态。")
    basis = _optional_text(allocation_basis, "allocation_basis", 4000)
    rule = _optional_text(allocation_rule_version, "allocation_rule_version", 64)
    direct = assignment_code == ExpenseInput.Assignment.DIRECT
    if direct != (project_id is not None):
        raise ValidationError("明确项目的费用须指定项目，待分摊费用不虚构项目归属。")
    if (basis or rule) and assignment_code != ExpenseInput.Assignment.SHARED:
        raise ValidationError("分摊依据仅用于共享费用。")
    if rule and not basis:
        raise ValidationError("登记分摊规则版本时须保留对应依据。")
    value = _decimal(amount, "amount", 18, 2)
    if value is None:
        raise ValidationError("须提供来源费用金额。")

    query = ExpenseInput.objects.filter(expense_key=key)
    # 即使尚未归属项目，更正及确认也使用同一费用的首版作为稳定锁。
    query.select_for_update().filter(revision_no=1).first()
    if project_id is not None:
        _get(Project.objects, "project_id", pk=project_id)
    if department_id is not None:
        _get(Department.objects, "department_id", pk=department_id)
    details = {
        "expense_key": key, "period_month": month, "expense_category_code": expense_category_code,
        "amount": value, "assignment_code": assignment_code, "project_id": project_id, "department_id": department_id,
        "allocation_basis": basis, "allocation_rule_version": rule,
    }
    return _record(
        query, _identity(source_system_code, source_record_key, source_version_key, source_line_key), details,
        source_reference=source_reference, source_file_id=source_file_id, supersedes_id=supersedes_id,
        correction_reason=correction_reason, actor_id=actor_id,
    )


@transaction.atomic
def confirm_expense_input(input_id, *, actor_id=None):
    """确认来源费用事实及已知归属，不执行分摊。"""

    reference = _get(ExpenseInput.objects.only("expense_key"), "input_id", pk=input_id)
    query = ExpenseInput.objects.filter(expense_key=reference.expense_key)
    _get(query.select_for_update(), "input_id", revision_no=1)
    record = _get(query.select_for_update(), "input_id", pk=input_id)
    return _confirm(query, record, actor_id)
