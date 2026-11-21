"""按核算月和任用保存可追溯的计薪出勤及实际依据。"""

from django.db import models
from django.db.models import F, Q

from apps.hr.models import HrRecord, RecordStatus, ReviewableRecord, confirmation_time_constraint


class AttendanceSourceFields(models.Model):
    """保留人工或外部记录的稳定标识、版本和来源行。"""

    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey(
        "infra.PrivateFile", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        abstract = True


class AttendanceMonth(AttendanceSourceFields, ReviewableRecord):
    """员工核算月内某次任用或待分配出勤的一版汇总。"""

    class Unit(models.TextChoices):
        UNRESOLVED = "UNRESOLVED", "待确定"
        DAY = "DAY", "日"
        HOUR = "HOUR", "小时"
        SESSION = "SESSION", "场"

    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="attendance_months")
    # 按本版出勤月的任职历史冻结。无任用、跨部门或资料不足时仅全域经办可见。
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    employment = models.ForeignKey(
        "hr.Employment", on_delete=models.PROTECT, related_name="attendance_months", null=True, blank=True
    )
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True
    )
    required_units = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    credited_units = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    rest_units = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    unit_code = models.CharField(max_length=32, choices=Unit, default=Unit.UNRESOLVED)
    adjustment_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_attendance_month"
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "period_month", "revision_no"], name="hr_attendance_month_rev_uniq"
            ),
            models.UniqueConstraint(
                fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"],
                name="hr_attendance_month_src_uniq",
            ),
            models.UniqueConstraint(fields=["supersedes"], name="hr_attendance_month_prev_uniq"),
            models.CheckConstraint(
                condition=Q(period_month__day=1, revision_no__gt=0), name="hr_attendance_month_period"
            ),
            models.CheckConstraint(
                condition=(Q(required_units__isnull=True) | Q(required_units__gte=0))
                & (Q(credited_units__isnull=True) | Q(credited_units__gte=0))
                & (Q(rest_units__isnull=True) | Q(rest_units__gte=0)),
                name="hr_attendance_month_units",
            ),
            models.CheckConstraint(
                condition=Q(unit_code__in=["UNRESOLVED", "DAY", "HOUR", "SESSION"])
                & (
                    ~Q(status_code=RecordStatus.CONFIRMED)
                    | Q(
                        employment__isnull=False,
                        required_units__isnull=False,
                        credited_units__isnull=False,
                        unit_code__in=["DAY", "HOUR", "SESSION"],
                    )
                ),
                name="hr_attendance_month_confirm_input",
            ),
            confirmation_time_constraint("hr_attendance_month_conf_time"),
        ]


class AttendanceEvidence(AttendanceSourceFields, HrRecord):
    """一个汇总版本内的原始时段或人工确认依据。"""

    attendance_month = models.ForeignKey(AttendanceMonth, on_delete=models.PROTECT, related_name="evidence")
    line_no = models.PositiveIntegerField()
    live_participant = models.ForeignKey(
        "pm.LiveParticipant", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    business_date = models.DateField()
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    credited_units = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True)
    conversion_rule_snapshot = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_attendance_evidence"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(
                fields=["attendance_month", "line_no"], name="hr_attendance_evidence_line_uniq"
            ),
            models.UniqueConstraint(
                fields=[
                    "attendance_month", "source_system_code", "source_record_key", "source_version_key", "source_line_key",
                ],
                name="hr_attendance_evidence_src_uniq",
            ),
            models.CheckConstraint(
                condition=Q(line_no__gt=0)
                & (Q(started_at__isnull=True) | Q(ended_at__isnull=True) | Q(ended_at__gt=F("started_at"))),
                name="hr_attendance_evidence_range",
            ),
        ]
