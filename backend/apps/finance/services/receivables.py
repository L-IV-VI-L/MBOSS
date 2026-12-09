"""单项目人民币应收及核销。变更在项目行锁内校验，可重放确认流水。"""

from collections import defaultdict
from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Q, Subquery, Sum
from django.utils import timezone

from apps.finance.models import Receivable, ReceivableAllocation, ReceivableCorrection
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import ConfirmationStatus, Project
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _decimal, _get, _mark_confirmed, _project_lock, _required_text
from kit import money

PAGE_SIZE = 25
MAX_OPENING_ROWS = 200
BUCKETS = ("CURRENT", "DAYS_01_30", "DAYS_31_60", "DAYS_61_90", "DAYS_91_PLUS")


def _date(value, field, *, optional=False):
    if type(value) is date or value is None and optional:
        return value
    raise ValidationError({field: "请选择有效的业务日期。"})


def _amount(value):
    amount = _decimal(value, "amount", 18, 2)
    if amount is None or amount <= money.ZERO:
        raise ValidationError({"amount": "请输入大于零的人民币金额。"})
    return amount


def _source(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    return _required_text(value, "source_record_key", 128)


def _verify_source(project_id, system_code, record_key, line_key, *, excluding_id=None):
    if record_key is None:
        return
    matches = Receivable.objects.filter(project_id=project_id, source_system_code=system_code,
                                        source_record_key__iexact=record_key, source_line_key__iexact=line_key)
    if matches.exclude(pk=excluding_id).exists():
        raise ValidationError({"source_record_key": "本项目的原单行已登记。"})


def _validate_dates(recognized_on, opening_as_of, business_period_month=None):
    if recognized_on is not None:
        if opening_as_of is not None and opening_as_of < recognized_on:
            raise ValidationError({"opening_as_of": "期初日不得早于应收确认日。"})
    if business_period_month is not None and business_period_month.day != 1:
        raise ValidationError({"business_period_month": "业务月须使用月首日期。"})


def _replay(model, key, fingerprint):
    row = model.objects.filter(request_key=key).first()
    if row is not None and row.request_fingerprint != fingerprint:
        raise ValidationError({"request_key": "相同请求标识的内容已登记，须核对原记录。"})
    return row


def _save(model, key, fingerprint, values):
    # 不同项目用不同父锁，同一请求横跨项目时仍需要唯一索引作为最终防线。
    try:
        with transaction.atomic():
            return model.objects.create(request_key=key, request_fingerprint=fingerprint, **values)
    except IntegrityError as exc:
        existing = _replay(model, key, fingerprint)
        if existing is not None:
            return existing
        raise ValidationError("原单或核销请求与已有记录冲突，请核对来源。") from exc


@transaction.atomic
def record_receivable(*, project_id, request_key, receivable_no, amount, recognized_on=None, due_on=None,
                      source_record_key=None, source_system_code="FINANCE", source_line_key="ROOT",
                      business_period_month=None, opening_as_of=None, settlement_feedback_id=None, actor_id=None):
    """登记待确认应收。期初缺少原单或日期时保留在待补齐队列。"""
    values = {
        "receivable_no": _required_text(receivable_no, "receivable_no", 128),
        "amount": _amount(amount),
        "recognized_on": _date(recognized_on, "recognized_on", optional=True),
        "due_on": _date(due_on, "due_on", optional=True),
        "opening_as_of": _date(opening_as_of, "opening_as_of", optional=True),
        "business_period_month": _date(business_period_month, "business_period_month", optional=True),
        "source_record_key": _source(source_record_key),
        "source_system_code": _required_text(source_system_code, "source_system_code", 32).upper(),
        "source_line_key": _required_text(source_line_key, "source_line_key", 64),
        "settlement_feedback_id": settlement_feedback_id,
    }
    _validate_dates(recognized_on, opening_as_of, business_period_month)
    ready = all(values[key] is not None for key in ("recognized_on", "due_on", "source_record_key"))
    if opening_as_of is None and not ready:
        raise ValidationError("正式应收须填写确认日、到期日和原单号。")
    request_key = _required_text(request_key, "request_key", 64)
    project = _project_lock(project_id)
    fingerprint = _digest({
        "project_id": project.pk,
        **{key: value.isoformat() if isinstance(value, date) else money.fmt(value) if key == "amount" else value
           for key, value in values.items()},
    })
    existing = _replay(Receivable, request_key, fingerprint)
    if existing is not None:
        return existing
    _verify_source(project.pk, values["source_system_code"], values["source_record_key"], values["source_line_key"])
    if settlement_feedback_id is not None:
        _get(with_current_settlement_feedback(SettlementFeedback.objects.all()), "settlement_feedback_id",
             pk=settlement_feedback_id, project=project, feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT)
    return _save(Receivable, request_key, fingerprint, {
        **values, "project": project, "client_id": project.client_id,
        "status_code": ConfirmationStatus.DRAFT if ready else ConfirmationStatus.INCOMPLETE,
        "created_by_id": actor_id, "updated_by_id": actor_id,
    })


@transaction.atomic
def import_opening_receivables(*, project_id, opening_as_of, rows, actor_id=None):
    """同项目同截止日逐笔导入，任一行失败时回滚整个请求。"""
    _date(opening_as_of, "opening_as_of")
    if not isinstance(rows, (tuple, list)) or not 1 <= len(rows) <= MAX_OPENING_ROWS:
        raise ValidationError({"rows": f"请提供 1 至 {MAX_OPENING_ROWS} 条期初应收。"})
    allowed = {"request_key", "receivable_no", "amount", "recognized_on", "due_on", "source_record_key",
               "source_system_code", "source_line_key", "business_period_month"}
    required = {"receivable_no", "amount", "request_key"}
    if any(not isinstance(row, dict) or row.keys() - allowed or not required <= row.keys() for row in rows):
        raise ValidationError({"rows": "期初应收行缺少必要字段或包含无效字段。"})
    return [record_receivable(project_id=project_id, opening_as_of=opening_as_of, actor_id=actor_id, **row)
            for row in rows]


def _locked_receivable(receivable_id):
    reference = _get(Receivable.objects.only("project_id"), "receivable_id", pk=receivable_id)
    _project_lock(reference.project_id)
    return _get(Receivable.objects.select_for_update(), "receivable_id", pk=receivable_id)


@transaction.atomic
def complete_receivable(receivable_id, *, recognized_on, due_on, source_record_key, actor_id=None):
    """补齐期初缺失项，已存在的来源事实保持不变。"""
    row = _locked_receivable(receivable_id)
    values = {"recognized_on": _date(recognized_on, "recognized_on"), "due_on": _date(due_on, "due_on"),
              "source_record_key": _required_text(source_record_key, "source_record_key", 128)}
    _validate_dates(recognized_on, row.opening_as_of)
    if row.opening_as_of is None or any(getattr(row, key) not in (None, value) for key, value in values.items()):
        raise ValidationError("只能补齐期初缺失的日期及原单，现有事实须保留。")
    if row.status_code != ConfirmationStatus.INCOMPLETE:
        return row
    _verify_source(row.project_id, row.source_system_code, values["source_record_key"], row.source_line_key,
                   excluding_id=row.pk)
    for key, value in values.items():
        setattr(row, key, value)
    row.status_code = ConfirmationStatus.DRAFT
    row.updated_by_id = actor_id
    try:
        with transaction.atomic():
            row.save(update_fields=(*values, "status_code", "updated_by", "updated_at"))
    except IntegrityError as exc:
        raise ValidationError("补齐后的原单与已有应收冲突。") from exc
    return row


@transaction.atomic
def confirm_receivable(receivable_id, *, actor_id=None):
    row = _locked_receivable(receivable_id)
    if row.status_code == ConfirmationStatus.CONFIRMED:
        return row
    if row.status_code != ConfirmationStatus.DRAFT:
        raise ValidationError("须补齐确认日、到期日及原单再确认。")
    if row.settlement_feedback_id is not None and not with_current_settlement_feedback(
            SettlementFeedback.objects.filter(project_id=row.project_id, feedback_kind_code="SETTLEMENT")
    ).filter(pk=row.settlement_feedback_id).exists():
        raise ValidationError("关联结算版本已变化，请根据当前确认版登记应收。")
    return _mark_confirmed(row, actor_id)


def _start(row):
    return row.opening_as_of or row.recognized_on


def _receipt_or_refund(project_id, feedback_id, kind):
    return _get(with_current_settlement_feedback(SettlementFeedback.objects.all()), "feedback_id",
                pk=feedback_id, project_id=project_id, feedback_kind_code=kind)


def _cash_feedback_rows(evidence):
    identity = Q(project_id=evidence.project_id, financial_record_key__iexact=evidence.financial_record_key) | Q(
        source_system_code=evidence.source_system_code,
        source_record_key__iexact=evidence.source_record_key, source_line_key__iexact=evidence.source_line_key,
    )
    return SettlementFeedback.objects.filter(identity, feedback_kind_code=evidence.feedback_kind_code)


def lock_cash_feedback_origins(evidence):
    """在项目锁后按顺序锁定已登记的候选原凭据，避免并发确认两次。"""
    list(_cash_feedback_rows(evidence).select_for_update().order_by("pk").values_list("pk", flat=True))


def _verify_cash_identity(evidence):
    siblings = with_current_settlement_feedback(_cash_feedback_rows(evidence))
    if siblings.exclude(feedback_key=evidence.feedback_key).exists():
        raise ValidationError("原财务凭据已使用另一条反馈链，请沿原链更正。")


def _signed(kind, amount):
    return amount if kind == ReceivableAllocation.Kind.ALLOCATE else money.sub(money.ZERO, amount)


def _net(query):
    amounts = query.aggregate(
        up=Sum("amount", filter=Q(kind=ReceivableAllocation.Kind.ALLOCATE), default=money.ZERO),
        down=Sum("amount", filter=Q(kind=ReceivableAllocation.Kind.REVERSE), default=money.ZERO),
    )
    return money.sub(amounts["up"], amounts["down"])


def _posting_balances(capacity, movements, on, deductions=()):
    """返回生效日余额和可入账额度。后补流水还须覆盖此后已经登记的占用。"""
    consumed = defaultdict(lambda: money.ZERO)
    for effective_on, kind, amount in movements:
        consumed[effective_on] = money.add(consumed[effective_on], _signed(kind, amount))
    for effective_on, amount in deductions:
        consumed[effective_on] = money.add(consumed[effective_on], amount)
    consumed.setdefault(on, money.ZERO)
    available = on_date = lowest = capacity
    for effective_on, amount in sorted(consumed.items()):
        available = money.sub(available, amount)
        if effective_on == on:
            on_date = lowest = available
        elif effective_on > on:
            lowest = min(lowest, available)
    return on_date, lowest


def _refunds_for(receipt):
    return with_current_settlement_feedback(SettlementFeedback.objects.filter(
        project_id=receipt.project_id, feedback_kind_code=SettlementFeedback.Kind.REFUND,
        related_financial_record_key__iexact=receipt.financial_record_key, collection_amount__isnull=False,
    ))


def _posting_fields(row, request_key, effective_on, amount, kind, actor_id):
    request_key = _required_text(request_key, "request_key", 64)
    fields = {"receivable_id": row.pk, "effective_on": _date(effective_on, "effective_on"),
              "amount": _amount(amount), "kind": kind}
    return request_key, fields, {"created_by_id": actor_id, "updated_by_id": actor_id}


def _posting_digest(fields):
    return _digest({**fields, "effective_on": fields["effective_on"].isoformat(), "amount": money.fmt(fields["amount"])})


def _allocation_limits(row, receipt_id, effective_on):
    """项目锁内核对凭据及生效日，计算当日应收余额和两边可追加核销的额度。"""
    receipt = _receipt_or_refund(row.project_id, receipt_id, SettlementFeedback.Kind.COLLECTION)
    _verify_cash_identity(receipt)
    if row.status_code != ConfirmationStatus.CONFIRMED or effective_on < _start(row):
        raise ValidationError("应收须已确认，核销日须达到应收的生效日期。")
    if not receipt.collection_amount or receipt.collection_amount <= 0 or effective_on < timezone.localdate(receipt.occurred_at):
        raise ValidationError("到账须为确认的正金额，核销日不得早于到账日。")
    ledger = ReceivableAllocation.objects.filter(receipt__feedback_key=receipt.feedback_key)
    refund_rows = list(_refunds_for(receipt))
    if len({item.financial_record_key.casefold() for item in refund_rows}) != len(refund_rows):
        raise ValidationError("原到账关联到重复退款凭据，请先核对。")
    refunds = [(timezone.localdate(item.occurred_at), abs(item.collection_amount)) for item in refund_rows]
    balance, receivable_limit = _receivable_balances(row, effective_on)
    _, receipt_available = _posting_balances(receipt.collection_amount, ledger.values_list("effective_on", "kind", "amount"),
                                            effective_on, refunds)
    return balance, max(receivable_limit, money.ZERO), max(receipt_available, money.ZERO)


@transaction.atomic
def preview_receivable_allocation(receivable_id, *, receipt_id, effective_on, amount):
    """试算核销生效日的剩余应收。释放项目锁后由正式提交重新校验。"""
    row = _locked_receivable(receivable_id)
    amount = _amount(amount)
    balance, receivable_limit, receipt_available = _allocation_limits(row, receipt_id, _date(effective_on, "effective_on"))
    maximum = min(receivable_limit, receipt_available)
    return {"receipt_available": money.fmt(receipt_available), "amount": money.fmt(amount),
            "max_allocatable": money.fmt(maximum),
            "remaining_balance": money.fmt(money.sub(balance, amount)) if amount <= maximum else None}


@transaction.atomic
def allocate_receivable(receivable_id, *, request_key, receipt_id, effective_on, amount, actor_id=None):
    row = _locked_receivable(receivable_id)
    key, fields, actor = _posting_fields(row, request_key, effective_on, amount, ReceivableAllocation.Kind.ALLOCATE,
                                        actor_id)
    fields["receipt_id"] = receipt_id
    fingerprint = _posting_digest(fields)
    existing = _replay(ReceivableAllocation, key, fingerprint)
    if existing is not None:
        return existing
    _, receivable_limit, receipt_available = _allocation_limits(row, receipt_id, effective_on)
    if fields["amount"] > receivable_limit:
        raise ValidationError("核销超过应收可用余额。")
    if fields["amount"] > receipt_available:
        raise ValidationError("核销超过到账可用余额。")
    return _save(ReceivableAllocation, key, fingerprint, {**fields, **actor})


@transaction.atomic
def reverse_receivable(receivable_id, *, request_key, allocation_id, effective_on, amount, refund_id=None, actor_id=None):
    row = _locked_receivable(receivable_id)
    key, fields, actor = _posting_fields(row, request_key, effective_on, amount, ReceivableAllocation.Kind.REVERSE,
                                        actor_id)
    original = _get(row.movements.select_related("receipt"), "allocation_id", pk=allocation_id,
                    kind=ReceivableAllocation.Kind.ALLOCATE)
    fields.update(receipt_id=original.receipt_id, original_id=original.pk, refund_id=refund_id)
    fingerprint = _posting_digest(fields)
    existing = _replay(ReceivableAllocation, key, fingerprint)
    if existing is not None:
        return existing
    already_reversed = original.reversals.aggregate(total=Sum("amount", default=money.ZERO))["total"]
    if effective_on < original.effective_on or fields["amount"] > money.sub(original.amount, already_reversed):
        raise ValidationError("冲回日期或金额超过原核销可冲回范围。")
    if refund_id is not None:
        refund = _receipt_or_refund(row.project_id, refund_id, SettlementFeedback.Kind.REFUND)
        receipt = original.receipt
        _verify_cash_identity(receipt)
        _verify_cash_identity(refund)
        applied = ReceivableAllocation.objects.filter(refund__feedback_key=refund.feedback_key).aggregate(
            total=Sum("amount", default=money.ZERO),
        )["total"]
        if (
            not refund.collection_amount or refund.related_financial_record_key is None
            or refund.related_financial_record_key.casefold() != receipt.financial_record_key.casefold()
            or timezone.localdate(refund.occurred_at) < timezone.localdate(receipt.occurred_at)
            or effective_on < timezone.localdate(refund.occurred_at)
            or fields["amount"] > money.sub(abs(refund.collection_amount), applied)
        ):
            raise ValidationError("退款凭据与原到账、冲回日期或剩余金额不符。")
    return _save(ReceivableAllocation, key, fingerprint, {**fields, **actor})


def check_cash_feedback_confirmation(record):
    """项目锁内校验原单身份及余额占用，已采用凭据保留可回放。"""
    _verify_cash_identity(record)
    if record.revision_no <= 1:
        return
    if SettlementFeedback.objects.filter(feedback_key=record.feedback_key, bankclaim__isnull=False).exists():
        raise ValidationError("银行认领凭据须保留原流水对应的金额。")
    if record.feedback_kind_code == SettlementFeedback.Kind.COLLECTION:
        if _net(ReceivableAllocation.objects.filter(receipt__feedback_key=record.feedback_key)) > money.ZERO:
            raise ValidationError("到账仍有有效核销，请先处理原核销再确认更正。")
    elif record.feedback_kind_code == SettlementFeedback.Kind.REFUND and ReceivableAllocation.objects.filter(
        refund__feedback_key=record.feedback_key,
    ).exists():
        raise ValidationError("退款已用于应收冲回，须保留该凭据，另行登记修正依据。")


def _receivable_balances(row, on):
    """本金更正从各自生效日参与余额及后续可核销额度计算。"""
    adjustments = [(day, -delta) for day, delta in row.corrections.values_list("effective_on", "delta")]
    return _posting_balances(row.amount, row.movements.values_list("effective_on", "kind", "amount"), on, adjustments)


def receivable_available(row, on):
    """已登记流水和本金更正约束下，还能从指定日期起核销的额度。"""
    _, available = _receivable_balances(row, on)
    return available


def _dated(query, as_of):
    before = Q(movements__effective_on__lte=as_of)
    return query.annotate(
        corrected_principal=Subquery(ReceivableCorrection.objects.filter(receivable_id=OuterRef("pk"),
            effective_on__lte=as_of).order_by("-effective_on", "-pk").values("corrected_amount")[:1]),
        allocated_on=Sum("movements__amount", filter=before & Q(movements__kind="ALLOCATE"), default=money.ZERO),
        reversed_on=Sum("movements__amount", filter=before & Q(movements__kind="REVERSE"), default=money.ZERO),
    )


def _status(row, as_of):
    balance = age_days = overdue_days = bucket = None
    start = _start(row)
    if row.status_code == ConfirmationStatus.CONFIRMED and start <= as_of:
        balance = money.add(row.corrected_principal or row.amount, row.reversed_on, money.sub(money.ZERO, row.allocated_on))
        age_days = (as_of - row.recognized_on).days
        # 当前逾期只针对截至日仍欠的款项。冲回后从原到期日重新判断。
        overdue_days = max(0, (as_of - row.due_on).days) if balance else 0
        bucket = "SETTLED" if not balance else BUCKETS[sum(overdue_days > v for v in (0, 30, 60, 90))]
    return {"balance": money.fmt(balance) if balance is not None else None,
            "age_days": age_days, "overdue_days": overdue_days, "aging_bucket": bucket}


def receivable_payload(row, as_of=None):
    """将业务字段映射为隔离预览使用的结构。"""
    base = {key: getattr(row, key) for key in (
        "id", "project_id", "client_id", "receivable_no", "recognized_on", "due_on", "opening_as_of",
        "business_period_month", "source_record_key", "source_system_code", "source_line_key", "status_code",
        "currency_code", "settlement_feedback_id", "confirmed_at",
    )}
    base["amount"] = money.fmt(getattr(row, "corrected_principal", None) or row.amount)
    return {**base, **_status(row, as_of)} if as_of is not None else base


def movement_payload(row):
    return {**{key: getattr(row, key) for key in ("id", "receivable_id", "receipt_id", "refund_id", "original_id",
                                                "kind", "effective_on", "created_at")},
            "amount": money.fmt(row.amount)}


def list_receivables(*, project_id, as_of, page=1):
    """应收余额和账龄先按完整范围求和，再分页明细。"""
    _date(as_of, "as_of")
    if type(page) is not int or page < 1:
        raise ValidationError({"page": "页码必须大于零。"})
    project = _get(Project.objects, "project_id", pk=project_id)
    query = Receivable.objects.filter(project=project).filter(
        Q(opening_as_of__lte=as_of) | Q(opening_as_of__isnull=True, recognized_on__lte=as_of),
    )
    rows = _dated(query, as_of).order_by("due_on", "pk")
    buckets = dict.fromkeys(BUCKETS, money.ZERO)
    start, end = (page - 1) * PAGE_SIZE, page * PAGE_SIZE
    results, pending, count = [], 0, 0
    for index, row in enumerate(rows.iterator()):
        record = receivable_payload(row, as_of)
        if record["aging_bucket"] in buckets:
            bucket = record["aging_bucket"]
            buckets[bucket] = money.add(buckets[bucket], record["balance"])
        pending += int(record["balance"] is None and row.status_code != "VOID")
        count += 1
        if start <= index < end:
            results.append(record)
    return {"project_id": project.pk, "as_of": as_of, "page": page, "page_size": PAGE_SIZE, "total_count": count,
            "results": results, "totals": {"outstanding": money.fmt(money.sum_money(buckets.values())),
                                          "pending_count": pending,
                                          "buckets": {key: money.fmt(value) for key, value in buckets.items()}}}


def _feedback_payload(record):
    return {"id": record.pk, "financial_record_key": record.financial_record_key,
            "related_financial_record_key": record.related_financial_record_key,
            "occurred_at": record.occurred_at, "amount": money.fmt(record.collection_amount),
            "revision_no": record.revision_no}


def get_receivable(receivable_id, *, as_of):
    _date(as_of, "as_of")
    row = _get(_dated(Receivable.objects.all(), as_of), "receivable_id", pk=receivable_id)
    facts = with_current_settlement_feedback(SettlementFeedback.objects.filter(
        project_id=row.project_id, collection_amount__isnull=False,
    )).order_by("-occurred_at", "-pk")
    receipts = facts.filter(feedback_kind_code=SettlementFeedback.Kind.COLLECTION, collection_amount__gt=0)
    refunds = facts.filter(feedback_kind_code=SettlementFeedback.Kind.REFUND).exclude(collection_amount=0)
    return {**receivable_payload(row, as_of), "movements": [
        movement_payload(item) for item in row.movements.filter(effective_on__lte=as_of).order_by("effective_on", "pk")
    ], "receipts": [_feedback_payload(item) for item in receipts], "refunds": [_feedback_payload(item) for item in refunds]}
