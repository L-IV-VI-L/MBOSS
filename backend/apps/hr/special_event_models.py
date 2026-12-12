"""招聘里程碑、财务奖励池及人工专项来源事实。"""

from django.db import models
from django.db.models import Q

from apps.hr.models import HrRecord, RecordStatus, ReviewableRecord, confirmation_time_constraint


RECRUITMENT_MILESTONES = (30, 60, 180)


class SpecialEventType(models.TextChoices):
    """专项事实分类，用于复核来源和关联对象。"""

    RECRUITMENT_MILESTONE = "RECRUITMENT_MILESTONE", "招聘里程碑"
    RECRUITMENT_OPTIMIZATION = "RECRUITMENT_OPTIMIZATION", "招聘优化事件"
    FINANCE_REWARD = "FINANCE_REWARD", "财务奖励池"
    DESIGN_FIXED = "DESIGN_FIXED", "设计固定绩效"
    PRIVATE_DOMAIN = "PRIVATE_DOMAIN", "私域绩效"
    TALENT = "TALENT", "达播绩效"
    MANUAL = "MANUAL", "人工专项奖扣"


class SpecialRewardTemplate(HrRecord):
    """HR 保存专项的计提条件；每次更改产生可回看的规则版本。"""

    name = models.CharField(max_length=128)
    event_type_code = models.CharField(max_length=32, choices=SpecialEventType.choices)
    terms = models.JSONField()
    series = models.UUIDField()
    revision_no = models.PositiveIntegerField()
    request_key = models.UUIDField()
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="successor")
    archived_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "hr_special_reward_template"
        constraints = [
            models.UniqueConstraint(fields=("series", "revision_no"), name="hr_srt_series_revision"),
            models.UniqueConstraint(fields=("created_by", "request_key"), name="hr_srt_actor_request"),
        ]


class SpecialEvent(ReviewableRecord):
    """保存一个专项来源的修订。确认版本保留原事实与金额依据。"""

    Type = SpecialEventType

    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True)

    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    event_key = models.CharField(max_length=128)
    event_type_code = models.CharField(max_length=32, choices=SpecialEventType.choices)
    occurred_on = models.DateField()
    recruited_employment = models.ForeignKey(
        "hr.Employment", on_delete=models.PROTECT, related_name="recruitment_milestones", null=True, blank=True,
    )
    recruiter_employee = models.ForeignKey(
        "hr.Employee", on_delete=models.PROTECT, related_name="+", null=True, blank=True,
    )
    # 个人专项指向事实发生时的任用。奖励池及尚待分配的招聘事件可空。
    beneficiary_employment = models.ForeignKey(
        "hr.Employment", on_delete=models.PROTECT, related_name="special_events", null=True, blank=True,
    )
    milestone_days = models.PositiveIntegerField(null=True, blank=True)
    recruitment_grade_code = models.CharField(max_length=32, null=True, blank=True)
    received_reward_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    project_expense_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    pool_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    manual_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    event_description = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_special_event"
        constraints = [
            models.UniqueConstraint(fields=["event_key", "revision_no"], name="hr_special_event_revision"),
            models.UniqueConstraint(fields=["supersedes"], name="hr_special_event_previous"),
            models.UniqueConstraint(
                fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"],
                name="hr_special_event_source",
            ),
            models.CheckConstraint(condition=Q(period_month__day=1), name="hr_special_event_month"),
            models.CheckConstraint(
                condition=Q(revision_no=1, supersedes__isnull=True)
                | Q(revision_no__gt=1, supersedes__isnull=False),
                name="hr_special_event_revision_link",
            ),
            models.CheckConstraint(
                condition=Q(event_type_code__in=SpecialEventType.values), name="hr_special_event_type",
            ),
            models.CheckConstraint(
                condition=Q(
                    event_type_code=SpecialEventType.RECRUITMENT_MILESTONE, recruited_employment__isnull=False,
                    milestone_days__isnull=False, milestone_days__in=RECRUITMENT_MILESTONES,
                ) | (~Q(event_type_code=SpecialEventType.RECRUITMENT_MILESTONE) & Q(milestone_days__isnull=True)),
                name="hr_special_event_milestone",
            ),
            models.CheckConstraint(
                condition=~Q(event_type_code=SpecialEventType.RECRUITMENT_MILESTONE, status_code=RecordStatus.CONFIRMED)
                | Q(recruiter_employee__isnull=False),
                name="hr_special_event_recruiter",
            ),
            confirmation_time_constraint("hr_special_event_confirmed"),
        ]
        indexes = [
            models.Index(fields=["recruited_employment", "milestone_days"], name="hr_special_event_milestone_idx"),
            models.Index(fields=["beneficiary_employment", "period_month"], name="hr_special_event_job_month"),
        ]

