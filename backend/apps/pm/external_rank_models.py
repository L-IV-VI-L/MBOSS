"""数据系统导出的整份主播榜单，以来源、项目、期间、指标分组留存历次确认。"""

from django.conf import settings
from django.db import models


class ExternalHostRank(models.Model):
    """单个版次保留原件、原名次和归属部门；部门调动不转移历史文件的读权。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="+")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    project_name = models.CharField(max_length=128)
    source_code = models.CharField(max_length=48)
    source_name = models.CharField(max_length=128)
    metric = models.CharField(max_length=64)
    period_start = models.DateField()
    period_end = models.DateField()
    revision_no = models.PositiveIntegerField()
    supersedes = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="successor")
    filename = models.CharField(max_length=128)
    sha256 = models.CharField(max_length=64)
    content = models.BinaryField()
    rankings = models.JSONField()
    reason = models.CharField(max_length=255, blank=True)
    confirmed_at = models.DateTimeField(auto_now_add=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "pm_external_host_rank"
        constraints = [
            models.UniqueConstraint(
                fields=("project", "source_code", "metric", "period_start", "period_end", "revision_no"),
                name="pm_host_rank_group_ver",
            ),
            models.CheckConstraint(
                condition=models.Q(period_start__lte=models.F("period_end"), revision_no__gt=0),
                name="pm_host_rank_valid_period",
            ),
        ]
