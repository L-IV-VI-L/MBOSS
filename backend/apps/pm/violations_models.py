"""项目违规事实、手工处理及可复核的人员责任。"""

from django.db import models
from django.db.models import F, Q

from .models import ConfirmableRecord, ProjectRecord, confirmation_time_constraint


class ViolationRule(ProjectRecord):
    """每次发布新增一版。历史登记保留当时采用的次数窗口及停播边界。"""

    revision_no = models.PositiveIntegerField(unique=True)
    window_days = models.PositiveSmallIntegerField(default=30)
    repeat_count = models.PositiveSmallIntegerField(default=2)
    major_stop_minutes = models.PositiveIntegerField(default=1440)
    long_stop_days = models.PositiveSmallIntegerField(default=3)
    boundary_level = models.CharField(max_length=1, choices=(("5", "五级"), ("6", "六级")), default="5")
    change_reason = models.CharField(max_length=255)

    class Meta:
        db_table = "pm_violation_rule"
        constraints = [models.CheckConstraint(
            condition=Q(window_days__gte=1, repeat_count__gte=2, major_stop_minutes__gte=1,
                        long_stop_days__gte=1, boundary_level__in=("5", "6")),
            name="pm_violation_rule_limits",
        )]


class Violation(ConfirmableRecord):
    """项目或场次的一版已记录违规事实。"""

    class Level(models.TextChoices):
        ONE = "1", "1 级"
        TWO = "2", "2 级"
        THREE = "3", "3 级"
        FOUR = "4", "4 级"
        FIVE = "5", "5 级"
        SIX = "6", "6 级"

    class Action(models.TextChoices):
        WARNING = "WARNING", "警告"
        STOP_STREAM = "STOP_STREAM", "停播"
        REMOVE_LINK = "REMOVE_LINK", "下链接"
        CANCEL_PERFORMANCE = "CANCEL_PERFORMANCE", "取消业绩"
        TARGETED = "TARGETED", "专项处理"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="violations")
    session = models.ForeignKey("pm.LiveSession", on_delete=models.PROTECT, null=True, blank=True, related_name="violations")
    violation_key = models.CharField(max_length=64)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_system_code = models.CharField(max_length=32, default="MANUAL")
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_fingerprint = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    occurrence_count = models.PositiveIntegerField(null=True, blank=True)
    grading_rule = models.ForeignKey(ViolationRule, on_delete=models.PROTECT, null=True, related_name="+")
    registered_participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, null=True, related_name="+")
    registered_count = models.PositiveBigIntegerField(null=True)
    cumulative_count = models.PositiveBigIntegerField(null=True)
    level_code = models.CharField(max_length=32, choices=Level.choices)
    assessment_point = models.CharField(max_length=128, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    action_code = models.CharField(max_length=32, choices=Action.choices, null=True, blank=True)
    stop_duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    restriction_ends_at = models.DateTimeField(null=True, blank=True)
    treatment_note = models.TextField(null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_violation"
        indexes = [models.Index(fields=["project", "occurred_at"], name="pm_violation_project_time"),
                   models.Index(fields=["assessment_point", "occurred_at"], name="pm_violation_point_time")]
        constraints = [
            models.UniqueConstraint(fields=["violation_key", "revision_no"], name="pm_violation_key_rev"),
            models.UniqueConstraint(fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"], name="pm_violation_source_version"),
            models.CheckConstraint(condition=Q(revision_no__gt=0, level_code__in=("1", "2", "3", "4", "5", "6")), name="pm_violation_level_rev"),
            models.CheckConstraint(condition=Q(restriction_ends_at__isnull=True) | Q(restriction_ends_at__gt=F("occurred_at")), name="pm_violation_end_time"),
            models.CheckConstraint(condition=Q(occurrence_count__isnull=True) | Q(occurrence_count__gte=1),
                                   name="pm_violation_count_positive"),
            confirmation_time_constraint("pm_violation_confirmed_time"),
        ]


class ViolationParty(ConfirmableRecord):
    """对某一违规版本与一名员工固定确认的责任及人事处理建议。"""

    class Responsibility(models.TextChoices):
        PRIMARY = "PRIMARY", "主要责任"
        SHARED = "SHARED", "共同责任"
        NONE = "NONE", "无责任"
        UNRESOLVED = "UNRESOLVED", "待确认"

    class HREffect(models.TextChoices):
        NONE = "NONE", "无后续处理"
        PERFORMANCE_REVIEW = "PERFORMANCE_REVIEW", "绩效待复核"
        WAGE_REVIEW = "WAGE_REVIEW", "工资待复核"
        UNRESOLVED = "UNRESOLVED", "待确认"

    violation = models.ForeignKey(Violation, on_delete=models.PROTECT, related_name="parties")
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    live_participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    responsibility_code = models.CharField(max_length=32, choices=Responsibility.choices)
    responsibility_note = models.TextField(null=True, blank=True)
    hr_effect_code = models.CharField(max_length=32, choices=HREffect.choices, default=HREffect.UNRESOLVED)
    proposed_deduction_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    performance_cancel_scope = models.TextField(null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_violation_party"
        constraints = [
            models.UniqueConstraint(fields=["violation", "employee", "revision_no"], name="pm_vparty_employee_rev"),
            models.CheckConstraint(condition=Q(revision_no__gt=0), name="pm_vparty_positive_rev"),
            models.CheckConstraint(
                condition=Q(proposed_deduction_amount__isnull=True) | Q(proposed_deduction_amount__gte=0, hr_effect_code__in=("PERFORMANCE_REVIEW", "WAGE_REVIEW")),
                name="pm_vparty_deduction_review",
            ),
            confirmation_time_constraint("pm_vparty_confirmed_time"),
        ]
