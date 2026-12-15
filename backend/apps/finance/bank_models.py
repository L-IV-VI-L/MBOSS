"""银行原流水与分次认领记录。只有认领份额进入品牌到账台账。"""
from django.db import models
from django.db.models import Q
from apps.infra.model_base import TimestampedModel


class BankEntry(TimestampedModel):
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    account_ref = models.CharField(max_length=80)
    bank_reference = models.CharField(max_length=100)
    payer = models.CharField(max_length=128)
    occurred_at = models.DateTimeField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    registered_by = models.ForeignKey("core.User", on_delete=models.PROTECT)
    # MySQL 唯一键允许多个 NULL。当前流水占用 True，撤销释放该号，历史原件不改号。
    active_slot = models.BooleanField(null=True, default=True, db_default=True)

    class Meta:
        db_table = "fin_bank_entry"
        constraints = [
            models.UniqueConstraint(fields=("account_ref", "bank_reference", "active_slot"), name="fin_bank_live_reference"),
            models.CheckConstraint(condition=Q(active_slot=True) | Q(active_slot__isnull=True), name="fin_bank_slot_valid"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="fin_bank_positive"),
        ]


class BankClaim(TimestampedModel):
    """每次认领对应唯一一张品牌到账凭据。"""
    entry = models.ForeignKey(BankEntry, on_delete=models.PROTECT, related_name="claims")
    receipt = models.OneToOneField("pm.SettlementFeedback", on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    request_key = models.UUIDField(unique=True)
    fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "fin_bank_claim"
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="fin_claim_positive")]
