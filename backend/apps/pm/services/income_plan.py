"""在项目已确认的合同期间和财务业务月上维护开票税率、预计回款日。"""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.pm.models import ConfirmationStatus as Status
from .finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
from .operations import _project_lock, _required_text
from .project_lifecycle import _active, _available_day, revise_project_terms


def contract_on(project, day):
    return _active(project.terms_versions, day).order_by("-revision_no").first()


def month_inputs(project, day):
    rows = project.monthly_finance_inputs.filter(period_month=day.replace(day=1)).order_by("-revision_no")
    return rows.first(), rows.filter(status_code=Status.CONFIRMED).first()


def check_version(record, version):
    if type(version) is not int or version != (record.revision_no if record else 0):
        raise ValidationError("记录已更新，请重新查询。")


@transaction.atomic
def set_invoice_rate(project_id, day, rate, version, reason, actor):
    project = _project_lock(project_id)
    _available_day(project, day)
    if rate not in ("0.06", "0.01"):
        raise ValidationError("请选择原图约定的合同税率。")
    reason = _required_text(reason, "change_reason", 4000)
    old = contract_on(project, day)
    check_version(old, version)
    if old and old.invoice_tax_rate == Decimal(rate):
        return old
    preserved = {key: getattr(old, key) for key in (
        "base_service_fee", "cooperation_mode_code", "commission_kind_code", "commission_rate",
        "commission_amount", "commission_note", "settlement_rate")} if old else {}
    return revise_project_terms(project_id=project_id, effective_on=day, terms_reference=reason, actor_id=actor,
                                invoice_tax_rate=rate, replace_effective_segment=True, **preserved)


@transaction.atomic
def set_collection_day(project_id, day, expected, version, reason, actor):
    project = _project_lock(project_id)
    _available_day(project, day)
    reason = _required_text(reason, "change_reason", 4000)
    if type(expected) is not date:
        raise ValidationError("请选择预计回款日期。")
    latest, current = month_inputs(project, day)
    check_version(latest, version)
    if latest and latest.status_code not in (Status.CONFIRMED, Status.VOID):
        raise ValidationError("该月有待办理的财务输入。")
    if current and current.expected_collection_on == expected:
        return current
    month = day.replace(day=1)
    preserved = {key: getattr(current, key) for key in (
        "project_penalty", "base_cost", "expense_rate", "sales_expense", "input_note")} if current else {}
    draft = record_monthly_finance_input(
        project_id=project_id, period_month=month, expected_collection_on=expected,
        source_system_code="WORKBENCH", source_record_key=f"COLLECTION-DATE-{project_id}-{month}",
        source_version_key=str(version + 1), source_reference=reason, supersedes_id=latest.pk if latest else None,
        correction_reason=reason if latest else None, actor_id=actor, **preserved)
    return confirm_monthly_finance_input(draft.pk, actor_id=actor)
