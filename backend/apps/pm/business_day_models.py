"""可追溯的品牌业务日无实播确认与撤销。"""

from django.db import models

from apps.pm.models import ProjectRecord


class BusinessDayReview(ProjectRecord):
    """保存同一品牌业务日的一版明确结论和核对依据。"""

    class Decision(models.TextChoices):
        NO_LIVE = "NO_LIVE", "确认无实播"
        REVOKED = "REVOKED", "撤销确认"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="business_day_reviews")
    business_date = models.DateField()
    revision_no = models.PositiveIntegerField()
    decision_code = models.CharField(max_length=16, choices=Decision.choices)
    basis = models.TextField()
    request_key = models.CharField(max_length=64)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="successor")
    invalidated_at = models.DateTimeField(null=True, blank=True)
    invalidated_by_session = models.ForeignKey("pm.LiveSession", on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "pm_business_day_review"
        constraints = [
            models.UniqueConstraint(fields=["project", "business_date", "revision_no"], name="pm_day_review_date_rev"),
            models.UniqueConstraint(fields=["project", "request_key"], name="pm_day_review_request"),
            models.CheckConstraint(condition=(
                models.Q(revision_no=1, supersedes__isnull=True, decision_code="NO_LIVE")
                | models.Q(revision_no__gt=1, supersedes__isnull=False, decision_code__in=("NO_LIVE", "REVOKED"))
            ), name="pm_day_review_revision"),
            models.CheckConstraint(condition=(
                models.Q(invalidated_at__isnull=True, invalidated_by_session__isnull=True)
                | models.Q(invalidated_at__isnull=False, invalidated_by_session__isnull=False, decision_code="NO_LIVE")
            ), name="pm_day_review_invalidation"),
        ]
