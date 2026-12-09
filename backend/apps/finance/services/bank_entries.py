"""正向人民币银行收款先入待认领池，再按实际归属生成项目到账凭据。"""
from datetime import datetime
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.finance.bank_models import BankClaim, BankEntry
from apps.finance.services import receivables
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text
from kit import money


@transaction.atomic
def register(department, actor, values):
    """以收款账户与银行流水号防重。重复提交只有原始内容完全一致才能复用。"""
    fields = dict(payer=_required_text(values["payer"], "payer", 128), department_id=department,
                  amount=receivables._amount(values["amount"]))
    try:
        when = datetime.fromisoformat(values["occurred_at"])
        if timezone.is_naive(when) or when > timezone.now():
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("请填写带时区且不晚于当前时间的到账时间。") from None
    fields["occurred_at"] = when
    entry, created = BankEntry.objects.get_or_create(
        account_ref=_required_text(values["account_ref"], "account_ref", 80).strip().upper(),
        bank_reference=_required_text(values["bank_reference"], "bank_reference", 100).strip().upper(),
        defaults={**fields, "registered_by_id": actor},
    )
    if not created and any(getattr(entry, key) != value for key, value in fields.items()):
        raise ValidationError("同账户同流水号的登记内容不一致。")
    return entry, created


@transaction.atomic
def claim(entry_id, project, amount, business_month, settlement_month, request_key, actor, *,
          receivable=None, effective_on=None):
    """锁原流水，分次认领。选了应收时，到账确认与核销在同一事务提交或回滚。"""
    entry = BankEntry.objects.select_for_update().get(pk=entry_id)
    amount = receivables._amount(amount)
    try:
        key = UUID(str(request_key))
    except ValueError:
        raise ValidationError("无效的认领请求。") from None
    fingerprint = _digest([entry.pk, project.pk, money.fmt(amount), str(business_month), str(settlement_month),
                           getattr(receivable, "pk", None), str(effective_on)])
    prior = BankClaim.objects.filter(request_key=key).first()
    if prior:
        if prior.fingerprint != fingerprint:
            raise ValidationError("请重新核对本次认领内容。")
        return prior
    prior_claims = entry.claims.select_related("receipt__project")
    first = prior_claims.order_by("pk").first()
    if first and first.receipt.project.client_id != project.client_id:
        raise ValidationError("同一客户的拆分须选该客户名下的品牌。")
    used = prior_claims.aggregate(total=Sum("amount"))["total"] or money.ZERO
    if money.add(used, amount) > entry.amount:
        raise ValidationError("认领金额大于银行流水剩余金额。")
    if receivable and (receivable.project_id != project.pk or effective_on is None or effective_on > timezone.localdate()):
        raise ValidationError("请核对核销日期与应收所属项目。")
    seq = prior_claims.count() + 1
    receipt = record_settlement_feedback(project_id=project.pk, feedback_key="bank-" + key.hex,
        business_period_month=business_month, settlement_period_month=settlement_month,
        feedback_kind_code="COLLECTION", financial_record_key=f"{entry.bank_reference}·{entry.pk}-{seq:02}",
        occurred_at=entry.occurred_at, collection_amount=amount, source_system_code="BANK_CLAIM",
        source_record_key=f"BANK-{entry.pk}", source_line_key=str(seq), source_version_key="1", actor_id=actor)
    confirm_settlement_feedback(receipt.pk, actor_id=actor)
    part = BankClaim.objects.create(entry=entry, receipt=receipt, amount=amount, request_key=key, fingerprint=fingerprint)
    if receivable:
        receivables.allocate_receivable(receivable.pk, receipt_id=receipt.pk, amount=amount,
            effective_on=effective_on, request_key="bank-ar-" + key.hex, actor_id=actor)
    return part
