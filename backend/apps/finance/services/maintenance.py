"""单据修改、签审、应收本金更正。写入口持有项目或报销行锁以及控制面锁。"""

from datetime import date, datetime
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.finance.commands import APPROVAL
from apps.finance.models import FinancialAction, ReceivableCorrection
from apps.finance.services import receivables as ar
from apps.finance.services.reimbursements import get_reimbursement, record_reimbursement, require_other_remarks
from apps.finance.services import payments
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import record_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text


def version(row):
    """更新时间与当前状态共同作为表单版本；迟到的签审不能推进新一轮。"""
    return _digest([row.pk, row.status_code, row.updated_at.isoformat()])


def date_value(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValidationError("请填写有效日期。") from None


def allowed_state(resource, code, row, actor):
    """补充状态机之外的行级条件，调用方仍需进行资源动作和字段授权。"""
    if resource == "finance.reimbursement":
        if code == "discard":
            return row.approval_round == 0
        if code == "withdraw" and not actor.is_superuser:
            return FinancialAction.objects.filter(
                resource=resource,
                object_id=row.pk,
                round_no=row.approval_round,
                action="submit",
                created_by_id=actor.pk,
            ).exists()
    if resource == "finance.receipt" and code in ("edit", "confirm", "void_draft", "revise"):
        if row.source_system_code == "BANK_CLAIM":
            return False
        later = SettlementFeedback.objects.filter(feedback_key=row.feedback_key, revision_no__gt=row.revision_no)
        return not (later.exclude(status_code="VOID") if code == "revise" else later).exists()
    return True


def touch(row, actor_id, **changes):
    for field, value in changes.items():
        setattr(row, field, value)
    row.updated_by_id = actor_id
    row.save(update_fields=(*changes, "updated_by", "updated_at"))


def update_receivable(row, code, data, event, actor):
    """草稿修订原单；确认后的本金差额只在生效日之后参与余额与核销校验。"""
    if code == "complete":
        ar.complete_receivable(
            row.pk,
            recognized_on=date_value(data["recognized_on"]),
            due_on=date_value(data["due_on"]),
            source_record_key=data["source_record_key"],
            actor_id=actor.pk,
        )
    elif code == "edit":
        recognized, due = date_value(data["recognized_on"]), date_value(data["due_on"])
        ar._validate_dates(recognized, row.opening_as_of, row.business_period_month)
        source = _required_text(data["source_record_key"], "source_record_key", 128)
        ar._verify_source(row.project_id, row.source_system_code, source, row.source_line_key, excluding_id=row.pk)
        touch(
            row,
            actor.pk,
            recognized_on=recognized,
            due_on=due,
            amount=ar._amount(data["amount"]),
            receivable_no=_required_text(data["receivable_no"], "receivable_no", 128),
            source_record_key=source,
            settlement_feedback_id=data.get("settlement_feedback_id", row.settlement_feedback_id),
        )
    elif code == "void_draft":
        touch(row, actor.pk, status_code="VOID")
    else:
        on = date_value(data["effective_on"])
        last = row.corrections.order_by("-effective_on", "-id").first()
        if on < (last.effective_on if last else ar._start(row)) or on > timezone.localdate():
            raise ValidationError("更正生效日须在应收生效、上次更正之后或当日，且不能在未来。")
        amount = ar._amount(data["corrected_amount"])
        delta = amount - (last.corrected_amount if last else row.amount)
        if not delta or ar.receivable_available(row, on) + delta < 0:
            raise ValidationError("更正金额须发生变化，且须覆盖已占用的核销余额。")
        ReceivableCorrection.objects.create(
            receivable=row,
            event=event,
            effective_on=on,
            corrected_amount=amount,
            delta=delta,
            created_by_id=actor.pk,
            updated_by_id=actor.pk,
        )
        touch(row, actor.pk)
    row.refresh_from_db()


def update_receipt(row, code, data, event, actor):
    """已确认回款保留旧版本；改错后由确认动作复查本次更正的实际核销占用。"""
    if code == "void_draft":
        touch(row, actor.pk, status_code="VOID")
        return
    try:
        when = datetime.fromisoformat(data["occurred_at"])
        if "T" not in data["occurred_at"]:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValidationError("请填写有效到账时间。") from None
    latest = SettlementFeedback.objects.filter(feedback_key=row.feedback_key).order_by("-revision_no").first()
    new = record_settlement_feedback(
        project_id=row.project_id,
        feedback_key=row.feedback_key,
        business_period_month=date_value(data["business_period_month"]),
        settlement_period_month=date_value(data["settlement_period_month"]),
        feedback_kind_code=row.feedback_kind_code,
        financial_record_key=row.financial_record_key,
        occurred_at=timezone.make_aware(when) if timezone.is_naive(when) else when,
        source_system_code=row.source_system_code,
        source_record_key=row.source_record_key,
        source_line_key=row.source_line_key,
        source_version_key="wb-" + str(event.pk),
        source_reference=row.source_reference,
        source_file_id=row.source_file_id,
        collection_amount=ar._amount(data["collection_amount"]),
        supersedes_id=latest.pk,
        correction_reason=data["correction_reason"],
        actor_id=actor.pk,
    )
    if code == "edit":
        touch(row, actor.pk, status_code="VOID")
    else:
        touch(row, actor.pk)
    event.snapshot = {"new_receipt_id": new.pk, "revision_no": new.revision_no}


def update_expense(row, code, data, event, actor):
    """每次重新提交从部门经理开始，并保留每一轮签审当时的完整原单。"""
    if code in payments.PAYMENT_ACTIONS:
        payments.apply_payment(row, code, data, event, actor)
        touch(row, actor.pk)
        return
    if code == "edit":
        record_reimbursement(
            **data,
            department_id=row.department_id,
            applicant_id=row.applicant_id,
            draft=row,
            request_key=event.request_key,
            actor_id=actor.pk,
        )
    elif code == "discard":
        # 误建凭证号释放后可以重新登记，原请求仍可通过历史事件追溯。
        touch(row, actor.pk, status_code="DISCARDED", voucher_identity=_digest(["discarded", row.pk]))
    elif code == "submit":
        require_other_remarks(row.lines.filter(subcategory_code="OTHER").values("line_no", "subcategory_code", "remark"))
        touch(row, actor.pk, status_code="DEPARTMENT", approval_round=row.approval_round + 1)
    elif code == "withdraw":
        touch(row, actor.pk, status_code="DRAFT")
    elif code == "send_back":
        touch(row, actor.pk, status_code="RETURNED")
    else:
        touch(row, actor.pk, status_code=APPROVAL[row.status_code][2])
    row.refresh_from_db()
    event.round_no = row.approval_round
    event.snapshot = get_reimbursement(row.pk)
