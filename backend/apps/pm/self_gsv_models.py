"""按本人实际参与段保留各次读数、截图原件、提交人和复核人。"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class PersonalGsvImage(models.Model):
    """与财务单据原件采用同样的事务化存储。图片无公共地址或临时文件到期时间。"""

    filename = models.CharField(max_length=128)
    media_type = models.CharField(max_length=32)
    sha256 = models.CharField(max_length=64)
    content = models.BinaryField()

    class Meta:
        db_table = "pm_personal_gsv_image"


class PersonalGsvEntry(models.Model):
    participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, related_name="gsv_entries")
    revision = models.PositiveIntegerField()
    before = models.DecimalField(max_digits=22, decimal_places=6, null=True)
    after = models.DecimalField(max_digits=22, decimal_places=6, null=True)
    screenshot = models.ForeignKey(PersonalGsvImage, on_delete=models.PROTECT, null=True, related_name="+")
    screenshot_after = models.ForeignKey(PersonalGsvImage, on_delete=models.PROTECT, null=True, related_name="+")
    submitted = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    reviewed_at = models.DateTimeField(null=True)
    confirmation_token = models.CharField(max_length=64, default="", blank=True)
    attributions = models.ManyToManyField("pm.PerformanceAttribution", related_name="personal_gsv_entries")

    class Meta:
        db_table = "pm_personal_gsv_entry"
        constraints = [
            models.UniqueConstraint(fields=["participant", "revision"], name="pm_self_gsv_revision"),
            models.CheckConstraint(condition=Q(before__gte=0) & Q(after__gte=0) & Q(after__gte=F("before")),
                                   name="pm_self_gsv_readings"),
            models.CheckConstraint(condition=Q(submitted=False) | (
                Q(before__isnull=False, after__isnull=False) & (Q(screenshot__isnull=False) | Q(screenshot_after__isnull=False))
            ), name="pm_self_gsv_submission"),
            models.CheckConstraint(condition=Q(reviewed_at__isnull=True, reviewed_by__isnull=True)
                                   | Q(reviewed_at__isnull=False, reviewed_by__isnull=False, submitted=True),
                                   name="pm_self_gsv_review"),
        ]

    @property
    def delta(self):
        return self.after - self.before if self.before is not None and self.after is not None else None

    @property
    def status(self):
        if self.reviewed_at is not None:
            return "CONFIRMED"
        return "SUBMITTED" if self.submitted else "DRAFT"
