"""正式财报按主体、种类和期间留存不可覆盖的私有原件。"""
from django.conf import settings
from django.db import models


class FinancialStatement(models.Model):
    """一版一行。受控主体名称取上传时快照，后续字典改名不改动原版。"""
    subject_code = models.CharField(max_length=48)
    subject_name = models.CharField(max_length=128)
    kind = models.CharField(max_length=16, choices=(("BALANCE", "资产负债表"), ("PROFIT", "利润表")))
    period_start = models.DateField(null=True)
    period_end = models.DateField()
    period_key = models.CharField(max_length=24)
    revision_no = models.PositiveIntegerField()
    supersedes = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="successor")
    status = models.CharField(max_length=16, default="DRAFT")
    remark = models.CharField(max_length=255, blank=True)
    filename = models.CharField(max_length=128)
    storage_key = models.CharField(max_length=64, unique=True)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    media_type = models.CharField(max_length=128)
    request_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    published_at = models.DateTimeField(null=True)
    withdrawn_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    withdrawn_at = models.DateTimeField(null=True)
    withdraw_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "fin_financial_statement"
        constraints = [
            models.UniqueConstraint(fields=("subject_code", "kind", "period_key", "revision_no"), name="fin_stmt_group_revision"),
            models.UniqueConstraint(fields=("uploaded_by", "request_key"), name="fin_stmt_upload_request"),
            models.CheckConstraint(condition=models.Q(kind="BALANCE", period_start__isnull=True) |
                                   models.Q(kind="PROFIT", period_start__isnull=False, period_start__lte=models.F("period_end")),
                                   name="fin_stmt_valid_period"),
            models.CheckConstraint(condition=models.Q(status__in=("DRAFT","PUBLISHED","SUPERSEDED","WITHDRAWN")),
                                   name="fin_stmt_valid_status"),
        ]
