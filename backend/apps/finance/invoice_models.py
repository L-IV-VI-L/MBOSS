"""财务开票登记的版本与原件；每份原件按对应单据的访问范围读取。"""
import uuid
from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.pm.models import ConfirmableRecord


class Invoice(ConfirmableRecord):
    invoice_key = models.UUIDField(default=uuid.uuid4, editable=False)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # 登记更正使用 supersedes；实际冲红与重开各有独立票号、原件和开票事实。
    exception_origin = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="exception_invoices")
    exception_kind = models.CharField(max_length=12, blank=True, choices=(("CREDIT", "冲红"), ("REISSUE", "凭红票重开"), ("REPLACE", "原票全额作废后换开")))
    exception_voucher = models.CharField(max_length=128, blank=True)
    cancellation_on = models.DateField(null=True, blank=True)
    cancellation_feedback = models.ForeignKey("pm.SettlementFeedback", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("pm.Client", on_delete=models.PROTECT, related_name="+")
    business_period_month = models.DateField()
    settlement_period_month = models.DateField()
    issued_on = models.DateField()
    subject_code = models.CharField(max_length=48)
    issuer_name = models.CharField(max_length=128)
    buyer_name = models.CharField(max_length=128)
    invoice_type = models.CharField(max_length=32)
    invoice_code = models.CharField(max_length=64, blank=True)
    invoice_no = models.CharField(max_length=128)
    net_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    gross_amount = models.DecimalField(max_digits=18, decimal_places=2)
    # 首版发票可采用一版已确认的结算。原单全额供经办人核对，分次开票可另填票面及理由。
    settlement_feedback = models.ForeignKey("pm.SettlementFeedback", null=True, blank=True,
                                            on_delete=models.PROTECT, related_name="+")
    suggested_gross_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    initial_adjustment_reason = models.CharField(max_length=255, blank=True)
    source_record_key = models.CharField(max_length=128)
    # 唯一根身份只在首次确认时写入，后续版本沿用该根，避免一张票跨项目重复确认。
    external_identity = models.CharField(max_length=64, unique=True, null=True, blank=True)
    feedback = models.OneToOneField("pm.SettlementFeedback", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    correction_reason = models.CharField(max_length=255, blank=True)
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)
    action_version = models.PositiveIntegerField(default=1)
    last_request = models.CharField(max_length=64, blank=True)
    last_fingerprint = models.CharField(max_length=64, blank=True)

    class Meta:
        db_table = "fin_invoice"
        constraints = [
            models.UniqueConstraint(fields=["invoice_key","revision_no"],name="uq_fin_invoice_version"),
            models.CheckConstraint(condition=Q(gross_amount__gte=0),name="ck_fin_invoice_gross"),
            models.CheckConstraint(condition=Q(net_amount__isnull=True)|Q(tax_amount__isnull=True)|
                                   Q(gross_amount=F("net_amount")+F("tax_amount")),name="ck_fin_invoice_parts"),
        ]


class InvoiceOriginal(models.Model):
    """一版只接受一份原件。字节与摘要同事务落库，列表查询不加载原件内容。"""
    invoice = models.OneToOneField(Invoice,on_delete=models.PROTECT,related_name="original")
    filename = models.CharField(max_length=128)
    media_type = models.CharField(max_length=64)
    sha256 = models.CharField(max_length=64)
    content = models.BinaryField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "fin_invoice_original"
