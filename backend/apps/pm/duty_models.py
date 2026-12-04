"""直播岗位的交接读数、实际参与段和部门经理确认记录。"""

from django.conf import settings
from django.db import models


class DutyPoint(models.Model):
    """一项实际交接的稳定标识；前后两位员工通过各自端点引用同一记录。"""

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pm_duty_point"


class DutyTask(models.Model):
    """已发布班次或临时顶班产生的个人任务，保存办理当时的项目归属。"""

    key = models.CharField(max_length=96, unique=True)
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT)
    shift = models.ForeignKey("pm.Shift", on_delete=models.PROTECT, null=True)
    shift_revision = models.PositiveIntegerField(null=True)
    planned_start_at = models.DateTimeField(null=True)
    planned_end_at = models.DateTimeField(null=True)
    business_date = models.DateField(db_index=True)
    project_version = models.ForeignKey("pm.ProjectVersion", on_delete=models.PROTECT)
    start = models.OneToOneField(DutyPoint, null=True, on_delete=models.PROTECT, related_name="starting_task")
    end = models.OneToOneField(DutyPoint, null=True, on_delete=models.PROTECT, related_name="ending_task")

    class Meta:
        db_table = "pm_duty_task"


class DutyReading(models.Model):
    """按版本留存指标原名、实际时刻、截图、填写人及交接对方的结论。"""

    class Metric(models.TextChoices):
        PAY = "PAY", "直播间用户支付金额"
        PAY_WITH_ANOMALIES = "PAY_WITH_ANOMALIES", "直播间用户支付金额（含异常交易）"

    class State(models.TextChoices):
        SINGLE = "SINGLE", "独立登记"
        PENDING = "PENDING", "待对方核对"
        CONFIRMED = "CONFIRMED", "双方已核对"
        DISPUTED = "DISPUTED", "交接有差异"

    point = models.ForeignKey(DutyPoint, on_delete=models.PROTECT, related_name="versions")
    revision = models.PositiveIntegerField()
    at = models.DateTimeField()
    metric = models.CharField(max_length=24, choices=Metric.choices)
    metric_name = models.CharField(max_length=64)
    unit = models.CharField(max_length=8, default="元")
    amount = models.DecimalField(max_digits=22, decimal_places=6)
    image = models.ForeignKey("pm.PersonalGsvImage", on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    author_task = models.ForeignKey(DutyTask, on_delete=models.PROTECT, related_name="+")
    note = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=12, choices=State.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    checked_at = models.DateTimeField(null=True)
    check_note = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "pm_duty_reading"
        constraints = [models.UniqueConstraint(fields=("point", "revision"), name="pm_duty_reading_rev"),
                       models.CheckConstraint(condition=models.Q(amount__gte=0), name="pm_duty_positive")]


class DutyReview(models.Model):
    """独立经办人将两端的确切版本对应到当前已确认实播参与段。"""

    task = models.ForeignKey(DutyTask, on_delete=models.PROTECT, related_name="reviews")
    participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT)
    start_version = models.ForeignKey(DutyReading, on_delete=models.PROTECT, related_name="+")
    end_version = models.ForeignKey(DutyReading, on_delete=models.PROTECT, related_name="+")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pm_duty_review"
        constraints = [models.UniqueConstraint(fields=("task", "participant", "start_version", "end_version"),
                                               name="pm_duty_review_source")]


class DutyGsvDecision(models.Model):
    """部门经理对一对确定的交接读数办理一次。旧决定随来源更正保留作历史。"""

    review = models.OneToOneField(DutyReview, on_delete=models.PROTECT, related_name="gsv_decision")
    approved = models.BooleanField()
    amount = models.DecimalField(max_digits=22, decimal_places=6)
    reason = models.CharField(max_length=255, blank=True)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "pm_duty_gsv_decision"
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gte=0), name="pm_duty_gsv_nonnegative"),
            models.CheckConstraint(condition=models.Q(approved=True) | ~models.Q(reason=""), name="pm_duty_return_reason"),
        ]
