"""手工登记或采用权重建议的项目月度目标分解明细。"""

from django.db import models
from django.db.models import Q

from .models import ProjectRecord


class TargetBreakdown(ProjectRecord):
    """固定某一月度目标版本明确登记的日期、直播间或人员目标。"""

    class Scope(models.TextChoices):
        DAY = "DAY", "业务日"
        ROOM = "ROOM", "直播间"
        EMPLOYEE = "EMPLOYEE", "项目成员"
        EMPLOYEE_DAY = "EMPLOYEE_DAY", "项目成员及业务日"
        UNRESOLVED = "UNRESOLVED", "范围待确认"

    class Metric(models.TextChoices):
        GSV = "GSV", "GSV"
        ROI = "ROI", "ROI"
        SETTLEMENT = "SETTLEMENT", "结款"

    monthly_target = models.ForeignKey("pm.MonthlyTarget", on_delete=models.PROTECT, related_name="breakdowns")
    line_no = models.PositiveIntegerField()
    target_scope_code = models.CharField(max_length=32, choices=Scope.choices)
    business_date = models.DateField(null=True, blank=True)
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    project_room = models.ForeignKey("pm.ProjectRoom", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    metric_code = models.CharField(max_length=32, choices=Metric.choices)
    target_value = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    weight = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    basis_note = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_target_breakdown"
        constraints = [
            models.UniqueConstraint(fields=["monthly_target", "line_no"], name="pm_target_breakdown_line"),
            models.CheckConstraint(condition=Q(line_no__gt=0), name="pm_target_breakdown_positive"),
            models.CheckConstraint(
                condition=(
                    Q(project_room__isnull=True) & (
                        Q(target_scope_code="DAY", business_date__isnull=False, member__isnull=True)
                        | Q(target_scope_code="EMPLOYEE", business_date__isnull=True, member__isnull=False)
                        | Q(target_scope_code="EMPLOYEE_DAY", business_date__isnull=False, member__isnull=False)
                        | Q(target_scope_code="UNRESOLVED", business_date__isnull=True, member__isnull=True)
                    )
                    | Q(target_scope_code="ROOM", business_date__isnull=True, member__isnull=True, project_room__isnull=False)
                ),
                name="pm_target_breakdown_scope",
            ),
        ]
