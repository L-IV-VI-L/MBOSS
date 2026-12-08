"""项目经营异常单保留发现来源与完整的分派、反馈、复盘记录。"""
from django.conf import settings
from django.db import models


class ProjectException(models.Model):
    """一份异常单按来源所属月和历史部门授权，办理进度独立于原业务单。"""

    class Status(models.TextChoices):
        OPEN = "OPEN", "待分派"
        ASSIGNED = "ASSIGNED", "待执行"
        IN_REVIEW = "IN_REVIEW", "待复盘"
        CLOSED = "CLOSED", "已关闭"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    month = models.DateField()
    shift = models.ForeignKey("pm.Shift", null=True, on_delete=models.PROTECT)
    health = models.ForeignKey("pm.ProjectHealthRequest", null=True, on_delete=models.PROTECT)
    receipt = models.OneToOneField("pm.ClientReceipt", null=True, on_delete=models.PROTECT, related_name="issue")
    title = models.CharField(max_length=120)
    description = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    revision = models.PositiveIntegerField(default=1)
    assignee = models.ForeignKey("pm.ProjectMember", null=True, on_delete=models.PROTECT)
    due_on = models.DateField(null=True)

    class Meta:
        db_table = "pm_project_exception"
        indexes = [models.Index(fields=("department", "month", "status"), name="pm_exception_dept_month")]
        constraints = [models.CheckConstraint(condition=(
            models.Q(shift__isnull=False, health__isnull=True, receipt__isnull=True)
            | models.Q(shift__isnull=True, health__isnull=False, receipt__isnull=True)
            | models.Q(shift__isnull=True, health__isnull=True, receipt__isnull=False)
        ), name="pm_exception_one_source")]

    @property
    def source(self):
        """按数据库单一来源约束取得实际原单。"""
        return self.shift or self.health or self.receipt


class ProjectExceptionEvent(models.Model):
    """每个成功的操作对应唯一事件；幂等标识和版本用于识别重发与过时页面。"""

    issue = models.ForeignKey(ProjectException, on_delete=models.PROTECT, related_name="events")
    revision = models.PositiveIntegerField()
    action = models.CharField(max_length=16)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, related_name="+")
    assignee = models.ForeignKey("pm.ProjectMember", null=True, on_delete=models.PROTECT, related_name="+")
    due_on = models.DateField(null=True)
    note = models.TextField()
    evidence = models.TextField(blank=True)
    verification_shift = models.ForeignKey("pm.Shift", null=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    request_key = models.CharField(max_length=64, unique=True)
    digest = models.CharField(max_length=64)

    class Meta:
        db_table = "pm_project_exception_event"
        constraints = [models.UniqueConstraint(fields=("issue", "revision"), name="pm_exception_event_rev")]
