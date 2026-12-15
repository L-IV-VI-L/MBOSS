"""从结算单据登记收入，用同一项目的原始结算编号防止重复入账。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import record_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _project_lock, _required_text
from apps.pm.workbench_params import day, instant


def void_income(row, reason, actor_id):
    """工作台已持有项目及最新结算版本锁。原结算号码保留，后续更正从该版续录。"""
    from apps.pm.services.workbench_changes import referenced
    if (row.feedback_kind_code != "SETTLEMENT" or row.source_system_code != "MBOSS_SETTLEMENT"
            or row.status_code != "DRAFT" or row.confirmed_at or referenced(row)):
        raise ValidationError("仅可撤销未采用的结算收入草稿。")
    row.void_reason = _required_text(reason, "correction_reason", 255)
    row.status_code = "VOID"
    row.updated_by_id = actor_id
    row.save(update_fields=["status_code", "void_reason", "updated_by", "updated_at"])
    return row


@transaction.atomic
def record_income(project_id, number, values, *, actor_id, prior=None):
    """更正保留原反馈链。确认由独立工作台动作办理，原版在新草稿确认前有效。"""
    _project_lock(project_id)
    number = _required_text(number, "settlement_no", 128)
    origin = _digest([project_id, number.casefold()])
    chain = prior.feedback_key if prior else "settled-" + origin
    rows = SettlementFeedback.objects.filter(project_id=project_id, feedback_kind_code="SETTLEMENT", financial_record_key=number)
    if rows.exclude(feedback_key=chain).exists():
        raise ValidationError("该项目已有同号结算，请从现有单据办理更正。")
    note = _required_text(values["source_reference"], "source_reference", 255)
    if values["recognized_income_amount"] is None:
        raise ValidationError("请登记结算单据确认的收入金额。")
    return record_settlement_feedback(
        project_id=project_id, feedback_key=chain, business_period_month=day(values["business_period_month"]),
        settlement_period_month=day(values["settlement_period_month"]), feedback_kind_code="SETTLEMENT",
        financial_record_key=number, occurred_at=instant(values["settled_at"]),
        recognized_income_amount=values["recognized_income_amount"], source_system_code="MBOSS_SETTLEMENT",
        # 来源单未填写实际结款时保留空值；旧客户端更正其他字段时沿用上一版已登记的值。
        settlement_amount=values.get("settlement_amount", prior.settlement_amount if prior else None),
        net_settlement_amount=values.get("net_settlement_amount", prior.net_settlement_amount if prior else None),
        tax_amount=prior.tax_amount if prior else None,
        related_financial_record_key=prior.related_financial_record_key if prior else None,
        source_record_key=origin, source_version_key=str(prior.revision_no + 1 if prior else 1),
        source_reference=note, supersedes_id=prior.pk if prior else None, correction_reason=values.get("correction_reason"),
        actor_id=actor_id,
    )
