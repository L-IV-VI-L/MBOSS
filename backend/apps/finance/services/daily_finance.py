"""财务日常流转。发票和应收沿用正式原单，日结从银行收款原件和实际付款取数。"""
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from apps.finance.bank_models import BankEntry
from apps.finance.daily_models import CashDay, CashDebit, CollectionTouch, InvoiceApplication, InvoiceHandover, PaymentPlan
from apps.finance.invoice_models import Invoice
from apps.finance.services.invoices import current_confirmed
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _decimal, _required_text
from kit import money


def key(value):
    try:
        return UUID(str(value))
    except ValueError:
        raise ValidationError("请求标识无效。") from None


def text(value, limit=500):
    return _required_text(value, "value", limit)


def currency(value):
    number = _decimal(value,"amount",18,2)
    if number is None:
        raise ValidationError("请填写金额。")
    return number


def positive(value):
    amount = currency(value)
    if amount <= 0:
        raise ValidationError("金额须大于零。")
    return amount


def request_invoice(project,buyer,amount,wanted_on,note,request_key,actor):
    values = dict(project=project,buyer=text(buyer,128),amount=positive(amount),wanted_on=wanted_on,requester=actor)
    note = text(note) if note else ""
    signature = _digest([project.pk,values["buyer"],money.fmt(values["amount"]),str(wanted_on),note,actor.pk])
    row,new = InvoiceApplication.objects.get_or_create(request_key=key(request_key),defaults={**values,"fingerprint":signature})
    if row.fingerprint!=signature:
        raise ValidationError("相同申请标识对应内容不同。")
    if new:
        InvoiceHandover.objects.create(application=row,actor=actor,state=row.state,note=note)
    return row


def valid_invoice(row, invoice):
    """交付前再次核对版本和退票，不能交付已经全冲、作废或待更正的票。"""
    return (invoice.project_id==row.project_id and invoice.buyer_name==row.buyer and invoice.gross_amount==row.amount
        and invoice.status_code=="CONFIRMED" and invoice.exception_kind!="CREDIT" and not invoice.cancellation_on
        and current_confirmed(invoice) and not Invoice.objects.filter(exception_origin__invoice_key=invoice.invoice_key,
            exception_kind__in=("CREDIT","REPLACE"),status_code="CONFIRMED").exists())


def advance_invoice(row,command,version,actor,*,note="",invoice=None,recipient="",channel="",changes=None):
    expected={"issue":("REQUESTED","ISSUED"),"return_request":("REQUESTED","ISSUED"),"resubmit":("RETURNED",),"deliver":("ISSUED",)}
    if row.version!=version or row.state not in expected[command]:
        raise ValidationError("申请状态已变化，请重新核对。")
    if command=="issue":
        if not valid_invoice(row,invoice) or InvoiceApplication.objects.filter(invoice_key=invoice.invoice_key).exclude(pk=row.pk).exists():
            raise ValidationError("该票不匹配或已被采用。")
        row.invoice, row.invoice_key, row.state = invoice,invoice.invoice_key,"ISSUED"
    elif command=="return_request":
        note = text(note)
        row.state="RETURNED"
    elif command=="resubmit":
        row.buyer, row.amount, row.wanted_on = text(changes["buyer"],128),positive(changes["amount"]),changes["wanted_on"]
        row.invoice=row.invoice_key=None
        row.state="REQUESTED"
    else:
        if not valid_invoice(row,row.invoice):
            raise ValidationError("原票已变化，请财务重新核对。")
        recipient,channel,note=text(recipient,128),text(channel,64),text(note)
        row.state="DELIVERED"
    row.version+=1
    row.save()
    InvoiceHandover.objects.create(application=row,actor=actor,state=row.state,note=note,invoice=row.invoice,
                                    recipient=recipient,channel=channel)


def contact(row,balance,actor,owner,kind,note,next_on,promised_on,request_key,previous):
    """以最后一次跟进版本防止交接后继续写入旧草稿。实际应收余额由授权调用方锁后重算。"""
    note=text(note)
    signature=_digest([row.pk,actor.pk,owner.pk,kind,note,str(next_on),str(promised_on)])
    token=key(request_key)
    former=CollectionTouch.objects.filter(request_key=token).first()
    if former:
        if former.fingerprint!=signature:
            raise ValidationError("相同跟进标识内容不一致。")
        return former
    last=row.contacts.order_by("-pk").first()
    if previous!=(last.pk if last else 0) or balance<=0:
        raise ValidationError("应收已结清或跟进记录已更新。")
    if kind=="follow" and (not last or last.owner_id!=actor.pk or owner.pk!=actor.pk):
        raise ValidationError("须由当前负责人登记沟通。")
    if next_on<timezone.localdate() or (promised_on and promised_on<timezone.localdate()):
        raise ValidationError("跟进日和本次承诺日期不能早于今天。")
    return CollectionTouch.objects.create(receivable=row,actor=actor,owner=owner,kind=kind,note=note,next_on=next_on,
        promised_on=promised_on,balance=balance,request_key=token,fingerprint=signature)


def schedule(approval,line_no,planned_on,actor,expected):
    plan=PaymentPlan.objects.select_for_update().filter(approval=approval,line_no=line_no).first()
    if expected!=(plan.version if plan else 0):
        raise ValidationError("付款安排已更新。")
    if plan:
        plan.planned_on,plan.actor,plan.version=planned_on,actor,plan.version+1
        plan.save()
        return plan
    return PaymentPlan.objects.create(approval=approval,line_no=line_no,planned_on=planned_on,actor=actor)


def debit(department_id,account,reference,paid_on,amount,note,actor,payment=None):
    account,reference=text(account,80).upper(),text(reference,128).upper()
    if paid_on>timezone.localdate():
        raise ValidationError("实际支出不能晚于今天。")
    duplicates=CashDebit.objects.filter(account_ref=account,reference=reference)
    if (payment and duplicates.filter(payment__isnull=True).exists()) or (not payment and duplicates.filter(payment__isnull=False).exists()):
        raise ValidationError("该流水已按另一种付款来源入账。")
    identity=_digest(["payment",payment.pk] if payment else ["other",account,reference])
    vals=dict(account_ref=account,reference=reference,department_id=department_id,paid_on=paid_on,amount=positive(amount),
              note=text(note),payment_id=payment.pk if payment else None)
    obj,new=CashDebit.objects.get_or_create(identity=identity,defaults={**vals,"actor":actor})
    if not new and any(getattr(obj,k)!=v for k,v in vals.items()):
        raise ValidationError("原支出已按其他内容登记。")
    return obj


def day_sources(account,start,end):
    """按北京时间归属自然日；同一银行原件只出现一次，认领或核销不增加收款。"""
    zone=ZoneInfo("Asia/Shanghai")
    first=datetime.combine(start,time.min,zone)
    after=datetime.combine(end+timedelta(days=1),time.min,zone)
    receipts=BankEntry.objects.filter(active_slot=True,account_ref=account,occurred_at__gte=first,occurred_at__lt=after).order_by("pk")
    payments=CashDebit.objects.filter(account_ref=account,paid_on__range=(start,end)).order_by("pk")
    return receipts,payments


def day_totals(receipts,payments):
    def total(rows):
        return rows.aggregate(total=Sum("amount"))["total"] or money.ZERO
    return total(receipts),total(payments)


def day_result(opening,bank,receipts,payments):
    incoming,outgoing=day_totals(receipts,payments)
    closing=money.sub(money.add(opening,incoming),outgoing)
    ids=[list(rows.values_list("id",flat=True)) for rows in (receipts,payments)]
    return dict(opening=opening,incoming=incoming,outgoing=outgoing,closing=closing,bank_balance=bank,
                difference=money.sub(bank,closing),source_hash=_digest(ids))


def save_day(account,day,department,actor,version,note,totals):
    previous=CashDay.objects.filter(account_ref=account,day=day).order_by("-version").first()
    if version!=(previous.version if previous else 0):
        raise ValidationError("已有新的核对记录。")
    if not isinstance(note,str) or (totals["difference"] and not note.strip()):
        raise ValidationError("有差额时须说明未达项或下一步核查事项。")
    amounts={k:totals[k] for k in ("opening","incoming","outgoing","bank_balance","source_hash")}
    return CashDay.objects.create(department_id=department,account_ref=account,day=day,actor=actor,
        version=version+1,note=text(note) if note else "",**amounts)
