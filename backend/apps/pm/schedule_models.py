"""排班模板、计划修订、发布快照及通知登记。"""

from django.conf import settings
from django.db import models

from apps.infra.model_base import TimestampedModel


class ScheduleRecord(TimestampedModel):
    """保留写入账号，隔离预览和受控导入允许空账号。"""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )

    class Meta:
        abstract = True


class ShiftCode(models.TextChoices):
    """项目直播间内的排班模板和班次编码。"""

    A = "A", "A 班"
    B = "B", "B 班"
    C = "C", "C 班"
    D = "D", "D 班"
    E = "E", "E 班"


class ScheduleStatus(models.TextChoices):
    """计划或发布批次的生命周期。"""

    DRAFT = "DRAFT", "草稿"
    PUBLISHED = "PUBLISHED", "已发布"
    CANCELLED = "CANCELLED", "已取消"


class ShiftTemplate(ScheduleRecord):
    """一个项目直播间班次编码在指定业务日期区间采用的钟点。"""

    Code = ShiftCode

    project_room = models.ForeignKey("pm.ProjectRoom", on_delete=models.PROTECT, related_name="shift_templates")
    shift_code = models.CharField(max_length=32, choices=ShiftCode.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()
    end_day_offset = models.PositiveIntegerField(default=0)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "pm_shift_template"
        constraints = [
            models.UniqueConstraint(
                fields=["project_room", "shift_code", "valid_from"], name="pm_sht_room_code_from",
            ),
            models.CheckConstraint(condition=models.Q(shift_code__in=ShiftCode.values), name="pm_sht_code"),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=models.F("valid_from")),
                name="pm_sht_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(end_day_offset__gt=0) | models.Q(end_time__gt=models.F("start_time")),
                name="pm_sht_time_order",
            ),
        ]


class ShiftTimeTemplate(ScheduleRecord):
    """直播间可重复套用的有序钟点集合，不包含员工或排班日期。"""

    project_room = models.ForeignKey("pm.ProjectRoom", on_delete=models.PROTECT, related_name="time_templates")
    name = models.CharField(max_length=64)
    segments = models.JSONField()

    class Meta:
        db_table = "pm_shift_time_template"
        constraints = [
            models.UniqueConstraint(fields=["project_room", "name"], name="pm_time_template_room_name"),
        ]


class Shift(ScheduleRecord):
    """一次计划班次的当前值，历史修改及发布内容独立保留。"""

    Status = ScheduleStatus
    Code = ShiftCode
    CUSTOM = "CUSTOM"

    project_room = models.ForeignKey("pm.ProjectRoom", on_delete=models.PROTECT, related_name="shifts")
    template = models.ForeignKey(
        ShiftTemplate, on_delete=models.PROTECT, null=True, blank=True, related_name="shifts",
    )
    project_version = models.ForeignKey(
        "pm.ProjectVersion", on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    shift_key = models.CharField(max_length=64, unique=True)
    shift_code = models.CharField(max_length=32, choices=[*ShiftCode.choices, (CUSTOM, "自定义时段")])
    business_date = models.DateField()
    planned_start_at = models.DateTimeField()
    planned_end_at = models.DateTimeField()
    status_code = models.CharField(max_length=32, choices=ScheduleStatus.choices, default=ScheduleStatus.DRAFT)
    current_revision_no = models.PositiveIntegerField(default=1)
    last_changed_at = models.DateTimeField()
    cancel_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_shift"
        indexes = [
            models.Index(fields=["project_room", "business_date", "planned_start_at"], name="pm_shift_room_day_start"),
            models.Index(fields=["business_date", "status_code"], name="pm_shift_day_status"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(shift_code__in=[*ShiftCode.values, "CUSTOM"]), name="pm_shift_plan_code",
            ),
            models.CheckConstraint(
                condition=models.Q(planned_end_at__gt=models.F("planned_start_at")), name="pm_shift_times",
            ),
            models.CheckConstraint(condition=models.Q(current_revision_no__gt=0), name="pm_shift_revision"),
            models.CheckConstraint(condition=models.Q(status_code__in=ScheduleStatus.values), name="pm_shift_status"),
            models.CheckConstraint(
                condition=~models.Q(status_code=ScheduleStatus.CANCELLED) | (
                    models.Q(cancel_reason__isnull=False) & ~models.Q(cancel_reason="")
                ),
                name="pm_shift_cancel_reason",
            ),
        ]


class ShiftParticipant(ScheduleRecord):
    """计划班次的当前人员角色和已填写的计划份额。"""

    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="participants")
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey(
        "pm.ProjectMember", on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    role_code = models.CharField(max_length=32)
    performance_share = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "pm_shift_participant"
        indexes = [models.Index(fields=["employee", "shift"], name="pm_shp_employee_shift")]
        constraints = [
            models.UniqueConstraint(fields=["shift", "employee", "role_code"], name="pm_shp_shift_employee_role"),
            models.CheckConstraint(
                condition=models.Q(performance_share__isnull=True) | models.Q(
                    role_code="HOST", performance_share__gte="0.10", performance_share__lte="1",
                ),
                name="pm_shp_host_share",
            ),
        ]


class ShiftRegistration(ScheduleRecord):
    """按已发布版本保留当班场控与实际填报账号。退回再报保留原单，核准才关联正式场次。"""

    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="registrations")
    shift_revision = models.PositiveIntegerField()
    control = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, related_name="+")
    session = models.OneToOneField("pm.LiveSession", null=True, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=12, choices=(("PENDING", "待确认"), ("RETURNED", "已退回"), ("CONFIRMED", "已实播")))
    actual_start_at = models.DateTimeField()
    actual_end_at = models.DateTimeField()
    entries = models.JSONField()
    # 仅保存指向原图的引用。列表读取不装载二进制，退回重提也不会覆盖旧版原件。
    screenshot = models.ForeignKey("pm.PersonalGsvImage", null=True, on_delete=models.PROTECT, related_name="+")
    screenshot_after = models.ForeignKey("pm.PersonalGsvImage", null=True, on_delete=models.PROTECT, related_name="+")
    review_note = models.CharField(max_length=500, blank=True)

    class Meta:
        db_table = "pm_shift_registration"
        indexes = [
            models.Index(fields=("shift", "shift_revision", "-id"), name="pm_reg_shift_rev"),
            models.Index(fields=("status", "shift"), name="pm_reg_status_shift"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(actual_end_at__gt=models.F("actual_start_at")), name="pm_reg_duration"),
            models.CheckConstraint(condition=(
                models.Q(status="CONFIRMED", session__isnull=False)
                | models.Q(status__in=("PENDING", "RETURNED"), session__isnull=True)
            ), name="pm_reg_session_state"),
        ]


class ShiftChange(ScheduleRecord):
    """一次班次创建、修改或取消的申请、审核结果和完整前后版本。"""

    class Review(models.TextChoices):
        PENDING = "PENDING", "待审核"
        APPROVED = "APPROVED", "已通过"
        REJECTED = "REJECTED", "已驳回"
        NOT_REQUIRED = "NOT_REQUIRED", "无需审核"

    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="changes")
    revision_no = models.PositiveIntegerField()
    base_revision_no = models.PositiveIntegerField()
    reason = models.TextField(null=True, blank=True)
    before_snapshot = models.JSONField()
    after_snapshot = models.JSONField()
    review_status_code = models.CharField(max_length=32, choices=Review.choices, default=Review.PENDING)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "pm_shift_change"
        constraints = [
            models.UniqueConstraint(fields=["shift", "revision_no"], name="pm_shc_shift_revision"),
            models.CheckConstraint(
                condition=models.Q(revision_no__gt=models.F("base_revision_no")), name="pm_shc_revision_order",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(review_status_code="PENDING", reviewed_at__isnull=True, applied_at__isnull=True)
                    | models.Q(review_status_code="APPROVED", reviewed_at__isnull=False, applied_at__isnull=False)
                    | models.Q(review_status_code="REJECTED", reviewed_at__isnull=False, applied_at__isnull=True)
                    | models.Q(review_status_code="NOT_REQUIRED", reviewed_at__isnull=True, applied_at__isnull=False)
                ),
                name="pm_shc_review_times",
            ),
        ]


class ScheduleRelease(ScheduleRecord):
    """品牌项目一次确认发布的业务日期范围及其发布版本。"""

    Status = ScheduleStatus

    published_department = models.ForeignKey("org.Department", on_delete=models.PROTECT, null=True, related_name="+")
    release_code = models.CharField(max_length=64)
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="schedule_releases")
    date_from = models.DateField()
    date_to = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    status_code = models.CharField(max_length=32, choices=ScheduleStatus.choices, default=ScheduleStatus.DRAFT)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    publish_note = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_schedule_release"
        indexes = [models.Index(fields=["project", "date_from", "date_to"], name="pm_sre_project_dates")]
        constraints = [
            models.UniqueConstraint(fields=["release_code", "revision_no"], name="pm_sre_code_revision"),
            models.CheckConstraint(condition=models.Q(date_to__gte=models.F("date_from")), name="pm_sre_date_order"),
            models.CheckConstraint(condition=models.Q(revision_no__gt=0), name="pm_sre_revision"),
            models.CheckConstraint(condition=models.Q(status_code__in=ScheduleStatus.values), name="pm_sre_status"),
            models.CheckConstraint(
                condition=~models.Q(status_code=ScheduleStatus.PUBLISHED) | models.Q(published_at__isnull=False),
                name="pm_sre_published_at",
            ),
        ]


class ScheduleReleaseItem(ScheduleRecord):
    """固定一份发布内容及发布时班次修订，不随当前计划调整。"""

    release = models.ForeignKey(ScheduleRelease, on_delete=models.PROTECT, related_name="items")
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="release_items")
    shift_revision_no = models.PositiveIntegerField()
    published_snapshot = models.JSONField()

    class Meta:
        db_table = "pm_schedule_release_item"
        constraints = [
            models.UniqueConstraint(fields=["release", "shift"], name="pm_sri_release_shift"),
            models.CheckConstraint(condition=models.Q(shift_revision_no__gt=0), name="pm_sri_shift_revision"),
        ]


class ScheduleNotification(ScheduleRecord):
    """发布版本对某一目标的通知意图及最近一次实际反馈。"""

    class Trigger(models.TextChoices):
        QUIET_60_MIN = "QUIET_60_MIN", "静默 60 分钟"
        NEXT_DAY_1700 = "NEXT_DAY_1700", "17:00 次日排班"

    class Status(models.TextChoices):
        PENDING = "PENDING", "待发送"
        SENT = "SENT", "已发送"
        FAILED = "FAILED", "失败"
        SUPERSEDED = "SUPERSEDED", "已替代"

    release = models.ForeignKey(ScheduleRelease, on_delete=models.PROTECT, related_name="notifications")
    notification_key = models.CharField(max_length=192, unique=True)
    trigger_code = models.CharField(max_length=32, choices=Trigger.choices)
    channel_code = models.CharField(max_length=32)
    recipient_key = models.CharField(max_length=128)
    scheduled_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    status_code = models.CharField(max_length=32, choices=Status.choices, default=Status.PENDING)
    external_message_key = models.CharField(max_length=128, null=True, blank=True)
    last_error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_schedule_notification"
        indexes = [models.Index(fields=["status_code", "scheduled_at"], name="pm_snt_status_scheduled")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(trigger_code__in=("QUIET_60_MIN", "NEXT_DAY_1700")), name="pm_snt_trigger",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status_code="PENDING", sent_at__isnull=True, attempt_count=0)
                    | models.Q(status_code="SENT", sent_at__isnull=False, attempt_count__gt=0)
                    | models.Q(status_code="FAILED", sent_at__isnull=True, attempt_count__gt=0)
                    | models.Q(status_code="SUPERSEDED", sent_at__isnull=True)
                ),
                name="pm_snt_attempt_state",
            ),
        ]
