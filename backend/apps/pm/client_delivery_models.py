"""客户月报与回执分别追加，内部办理信息不会写入对客快照。"""
from django.conf import settings
from django.db import models


class ClientDelivery(models.Model):
    """每个品牌月份的独立交付版冻结原单引用和商定展示的字段。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField()
    result = models.ForeignKey("pm.MonthResult", on_delete=models.PROTECT)
    target = models.ForeignKey("pm.MonthlyTarget", null=True, on_delete=models.PROTECT)
    metric = models.ForeignKey("pm.MonthlyMetric", null=True, on_delete=models.PROTECT)
    report = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_key = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64)

    class Meta:
        db_table = "pm_client_delivery"
        constraints = [models.UniqueConstraint(fields=("project", "period_month", "revision_no"),
                                               name="pm_client_delivery_version")]


class ClientReceipt(models.Model):
    """一条回执只属于一份交付版本，可追加多次客户反馈。"""

    class Kind(models.TextChoices):
        ACK = "ACK", "客户已确认"
        DISPUTE = "DISPUTE", "客户提出异议"

    delivery = models.ForeignKey(ClientDelivery, on_delete=models.PROTECT, related_name="receipts")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    note = models.CharField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_key = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64)

    class Meta:
        db_table = "pm_client_receipt"
