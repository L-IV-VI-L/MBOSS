"""项目转部门的提报、复核、指定生效日和落账凭据。"""

from django.conf import settings
from django.db import models

from apps.infra.model_base import TimestampedModel


class ProjectDepartmentTransfer(TimestampedModel):
    """项目未到指定日期时保留已批准的待生效指令，每次办理有独立记录。"""

    class Status(models.TextChoices):
        PENDING = "PENDING", "待复核"
        APPROVED = "APPROVED", "待生效"
        APPLIED = "APPLIED", "已生效"
        REJECTED = "REJECTED", "已驳回"
        LAPSED = "LAPSED", "生效条件已变化"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="department_transfers")
    from_department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    to_department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    effective_on = models.DateField()
    reason = models.TextField()
    request_key = models.CharField(max_length=64, unique=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    submit_member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, related_name="+")
    source_version = models.ForeignKey("pm.ProjectVersion", on_delete=models.PROTECT, related_name="+")
    status_code = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True)
    review_note = models.TextField(default="", blank=True)
    lapse_reason = models.TextField(default="", blank=True)
    applied_at = models.DateTimeField(null=True)
    applied_version = models.OneToOneField(
        "pm.ProjectVersion", on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        db_table = "pm_project_department_transfer"
        indexes = [
            models.Index(fields=["status_code", "effective_on"], name="pm_transfer_due"),
            models.Index(fields=["project", "status_code"], name="pm_transfer_project_state"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(from_department=models.F("to_department")), name="pm_transfer_distinct_dept"
            ),
            models.CheckConstraint(
                condition=models.Q(reviewed_by__isnull=True) | ~models.Q(reviewed_by=models.F("submitted_by")),
                name="pm_transfer_separate_actors",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status_code="PENDING",
                        reviewed_by__isnull=True,
                        reviewed_at__isnull=True,
                        applied_version__isnull=True,
                        applied_at__isnull=True,
                    )
                    | models.Q(
                        status_code__in=("APPROVED", "REJECTED", "LAPSED"),
                        reviewed_by__isnull=False,
                        reviewed_at__isnull=False,
                        applied_version__isnull=True,
                        applied_at__isnull=True,
                    )
                    | models.Q(
                        status_code="APPLIED",
                        reviewed_by__isnull=False,
                        reviewed_at__isnull=False,
                        applied_version__isnull=False,
                        applied_at__isnull=False,
                    )
                ),
                name="pm_transfer_review_outcome",
            ),
        ]
