"""核对指定工资批次版本的确认进度及各阶段冻结金额。"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch

from apps.hr.models import PayrollBatch, RecordStatus
from apps.hr.payroll_models import PaymentFeedback, TaxInput
from apps.hr.services.payroll import _amount, _open
from kit import money


CONFIRMED = RecordStatus.CONFIRMED
TOTAL_STAGES = ("gross", "tax", "net", "paid")
WORKFLOW_COUNTS = ("pending_gross_count", "pending_tax_count", "pending_net_count", "confirmed_net_count", "void_record_count")
PAYMENT_COUNTS = ("none", *(status.lower() for status in PaymentFeedback.Result.values))
LINEAGE_FIELDS = ("batch_code", "batch_kind_code", "period_month", "business_period_start", "business_period_end")


@dataclass(slots=True)
class _CurrencyTotals:
    """按币种记录实际采用的金额及各阶段覆盖。"""

    record_count: int = 0
    amounts: dict[str, Decimal] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)

    def add(self, stage, amount):
        self.amounts[stage] = self.amounts.get(stage, money.ZERO) + amount
        self.counts[stage] += 1

    def subtotal(self, stage):
        count = self.counts[stage]
        return {"amount": money.fmt(self.amounts[stage]) if count else None, "count": count,
                "complete": count > 0 and count == self.record_count}


def _latest_confirmed(model):
    confirmed = model.objects.filter(status_code=CONFIRMED)
    newer = confirmed.filter(payroll_record_id=OuterRef("payroll_record_id"), revision_no__gt=OuterRef("revision_no"))
    return confirmed.filter(~Exists(newer))


def _with_latest_feedback(rows):
    return rows.prefetch_related(
        Prefetch("taxinput_entries", queryset=_latest_confirmed(TaxInput), to_attr="latest_confirmed_tax"),
        Prefetch("paymentfeedback_entries", queryset=_latest_confirmed(PaymentFeedback), to_attr="latest_confirmed_payment"),
    )


def _frozen_amount(payload, key):
    return money.d(_amount(payload.get(key)))


@dataclass(frozen=True, slots=True)
class _PayrollFacts:
    """某一工资结果的冻结金额与当时实际达到的核算环节。"""

    stage: str
    gross: Decimal | None = None
    tax: Decimal | None = None
    net: Decimal | None = None
    paid: Decimal | None = None
    payment_status: str | None = None


def _read_payroll_facts(row, *, include_feedback=True):
    if not row.gross_confirmed_at:
        return _PayrollFacts("PENDING_GROSS")
    gross = _frozen_amount(_open(row), "gross_amount")
    if row.status_code != CONFIRMED:
        if not include_feedback:
            return _PayrollFacts("PENDING_TAX", gross=gross)
        tax = next(iter(row.latest_confirmed_tax), None)
        if tax is None or tax.gross_fingerprint != row.gross_fingerprint:
            return _PayrollFacts("PENDING_TAX", gross=gross)
        return _PayrollFacts("PENDING_NET", gross=gross, tax=_frozen_amount(_open(tax), "tax_amount"))

    # 实发按自身冻结快照回放，晚到的税额反馈仍属于原应发版本。
    net_payload = _open(row, net=True)
    net_amount = _frozen_amount(net_payload, "net_amount")
    if not include_feedback:
        return _PayrollFacts("CONFIRMED_NET", gross=gross, net=net_amount)
    tax_amount = _frozen_amount(net_payload, "tax_amount")

    payment = next(iter(row.latest_confirmed_payment), None)
    payment_status = payment.payment_status_code if payment else None
    paid_amount = None
    if payment_status == PaymentFeedback.Result.PAID:
        paid_amount = _frozen_amount(_open(payment), "payment_amount")
        if paid_amount != net_amount:
            raise ValidationError("实际付款金额与冻结实发无法核对。")
    return _PayrollFacts("CONFIRMED_NET", gross=gross, tax=tax_amount, net=net_amount, paid=paid_amount, payment_status=payment_status)


def _accumulate_payroll_facts(facts, totals, workflow, payments):
    totals.record_count += 1
    workflow[f"{facts.stage.lower()}_count"] += 1
    if facts.stage == "CONFIRMED_NET":
        payments[(facts.payment_status or "none").lower()] += 1
    for stage in TOTAL_STAGES:
        amount = getattr(facts, stage)
        if amount is not None:
            totals.add(stage, amount)


def _reconcile(batch, *, include_feedback=True):
    currencies = defaultdict(_CurrencyTotals)
    workflow, payments = Counter(), Counter()
    if batch.status_code == RecordStatus.VOID:
        record_count = workflow["void_record_count"] = batch.records.count()
    else:
        rows = batch.records.only(
            "employee", "employment", "batch", "status_code", "currency_code", "gross_confirmed_at", "gross_fingerprint",
            "amount_ciphertext", "key_version", "net_ciphertext", "net_key_version",
        ).order_by("pk")
        if include_feedback:
            rows = _with_latest_feedback(rows)
        record_count = 0
        for row in rows.iterator(chunk_size=200):
            record_count += 1
            if row.status_code == RecordStatus.VOID:
                workflow["void_record_count"] += 1
                continue
            facts = _read_payroll_facts(row, include_feedback=include_feedback)
            _accumulate_payroll_facts(facts, currencies[row.currency_code], workflow, payments)
    summary = {"record_count": record_count, **{key: workflow[key] for key in WORKFLOW_COUNTS},
               "payment_counts": {key: payments[key] for key in PAYMENT_COUNTS}}
    return summary, currencies


def _currency_summary(currencies):
    return [{"currency_code": currency, "record_count": totals.record_count,
             **{stage: totals.subtotal(stage) for stage in TOTAL_STAGES}}
            for currency, totals in sorted(currencies.items())]


def _stage_delta(current, previous, stage):
    if current.subtotal(stage)["complete"] and previous.subtotal(stage)["complete"]:
        return money.fmt(current.amounts[stage] - previous.amounts[stage])
    return None


def _prior_summary(batch, previous, summary, current_totals):
    if previous.revision_no + 1 != batch.revision_no or any(getattr(batch, key) != getattr(previous, key) for key in LINEAGE_FIELDS):
        raise ValidationError("工资批次的更正版本关系无法核对。")
    prior_summary, prior_totals = _reconcile(previous, include_feedback=False)
    differences = []
    for currency in sorted(current_totals.keys() | prior_totals.keys()):
        current, prior = current_totals.get(currency, _CurrencyTotals()), prior_totals.get(currency, _CurrencyTotals())
        differences.append({
            "currency_code": currency, "record_count_delta": current.record_count - prior.record_count,
            "previous_record_count": prior.record_count, "previous_gross": prior.subtotal("gross"), "previous_net": prior.subtotal("net"),
            "gross_delta": _stage_delta(current, prior, "gross"), "net_delta": _stage_delta(current, prior, "net"),
        })
    return {"batch_id": previous.pk, "batch_revision": previous.revision_no, "status_code": previous.status_code,
            "record_count": prior_summary["record_count"], "record_count_delta": summary["record_count"] - prior_summary["record_count"],
            "currency_differences": differences}


@transaction.atomic
def get_payroll_batch_reconciliation(*, batch_id):
    """读取所选批次及直接前版。各阶段仅汇总对应的确认金额，缺项保持为空。"""
    if type(batch_id) is not int or not 1 <= batch_id < 2**63:
        raise ValidationError({"batch_id": "请选择有效的工资批次版本。"})
    selection = PayrollBatch.objects.filter(pk=batch_id).values("supersedes_id").first()
    if selection is None:
        raise ValidationError({"batch_id": "所选工资批次版本不存在。"})
    prior_id = selection["supersedes_id"]
    # 与试算、确认和反馈使用同一批次锁。前版与所选版按主键顺序锁定。
    versions = PayrollBatch.objects.select_for_update().filter(pk__in={batch_id, prior_id} - {None}).order_by("pk")
    batches = {row.pk: row for row in versions}
    batch = batches[batch_id]
    with localcontext() as precision:
        precision.prec = 42
        summary, currencies = _reconcile(batch)
        currency_totals = _currency_summary(currencies)
        prior = _prior_summary(batch, batches[prior_id], summary, currencies) if prior_id is not None else None
    return {
        "batch_id": batch.pk, "batch_code": batch.batch_code, "batch_revision": batch.revision_no,
        "batch_kind_code": batch.batch_kind_code, "period_month": batch.period_month.isoformat(),
        "business_period_start": batch.business_period_start.isoformat(), "business_period_end": batch.business_period_end.isoformat(),
        "status_code": batch.status_code, "closed_at": batch.closed_at.isoformat() if batch.closed_at else None,
        "current": not PayrollBatch.objects.filter(supersedes_id=batch.pk).exists(),
        **summary, "currency_totals": currency_totals, "prior": prior,
    }
