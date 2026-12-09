"""财务日常办理记录。原票、原应收和实际付款继续由各自台账持有。"""
from django.db import models
from apps.infra.model_base import TimestampedModel


class InvoiceApplication(TimestampedModel):
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    buyer = models.CharField(max_length=128)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    wanted_on = models.DateField()
    requester = models.ForeignKey("core.User", on_delete=models.PROTECT)
    state = models.CharField(max_length=16, default="REQUESTED")
    invoice = models.ForeignKey("fin.Invoice", null=True, on_delete=models.PROTECT)
    invoice_key = models.UUIDField(null=True, unique=True)
    version = models.PositiveIntegerField(default=1)
    request_key = models.UUIDField(unique=True)
    fingerprint = models.CharField(max_length=64)


class InvoiceHandover(TimestampedModel):
    application = models.ForeignKey(InvoiceApplication, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey("core.User", on_delete=models.PROTECT)
    state = models.CharField(max_length=16)
    note = models.CharField(max_length=500)
    recipient = models.CharField(max_length=128, blank=True)
    channel = models.CharField(max_length=64, blank=True)
    invoice = models.ForeignKey("fin.Invoice", null=True, on_delete=models.PROTECT)


class CollectionTouch(TimestampedModel):
    """分派与沟通追加留痕，欠款金额快照仅用于回看当时的联系记录。"""
    receivable = models.ForeignKey("fin.Receivable", on_delete=models.PROTECT, related_name="contacts")
    actor = models.ForeignKey("core.User", on_delete=models.PROTECT, related_name="+")
    owner = models.ForeignKey("core.User", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=16)
    note = models.CharField(max_length=500)
    promised_on = models.DateField(null=True)
    next_on = models.DateField()
    balance = models.DecimalField(max_digits=18, decimal_places=2)
    request_key = models.UUIDField(unique=True)
    fingerprint = models.CharField(max_length=64)


class PaymentPlan(TimestampedModel):
    approval = models.ForeignKey("fin.FinancialAction", on_delete=models.PROTECT)
    line_no = models.PositiveIntegerField()
    planned_on = models.DateField()
    actor = models.ForeignKey("core.User", on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("approval","line_no"),name="fin_daily_plan_line")]


class CashDebit(TimestampedModel):
    """报销实付按原行关联；其他支出留付款凭据。首次归户不会再生成报销费用。"""
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    account_ref = models.CharField(max_length=80)
    reference = models.CharField(max_length=128)
    paid_on = models.DateField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    payment = models.OneToOneField("fin.ReimbursementPaymentLine",null=True,on_delete=models.PROTECT)
    identity = models.CharField(max_length=64,unique=True)
    note = models.CharField(max_length=500)
    actor = models.ForeignKey("core.User", on_delete=models.PROTECT)


class CashDay(TimestampedModel):
    """保存每次核对的原始余额及当时收支；补录后的事实与当时采用数可分别回查。"""
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    account_ref = models.CharField(max_length=80)
    day = models.DateField()
    opening = models.DecimalField(max_digits=18,decimal_places=2)
    incoming = models.DecimalField(max_digits=18,decimal_places=2)
    outgoing = models.DecimalField(max_digits=18,decimal_places=2)
    bank_balance = models.DecimalField(max_digits=18,decimal_places=2)
    note = models.CharField(max_length=500,blank=True)
    actor = models.ForeignKey("core.User",on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    source_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("account_ref","day","version"),name="fin_daily_cash_version")]
