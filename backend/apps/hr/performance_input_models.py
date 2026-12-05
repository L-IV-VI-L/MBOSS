"""按任用和业务范围保存采用的绩效来源及方案版本。"""

from django.db import models
from django.db.models import F, Q

from apps.hr.models import RecordStatus, ReviewableRecord, confirmation_time_constraint


class PerformanceInput(ReviewableRecord):
    """一项绩效核算输入的修订，确认后可按原始来源复核。"""

    input_key = models.CharField(max_length=64)
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True
    )
    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="performance_inputs")
    employment = models.ForeignKey(
        "hr.Employment", on_delete=models.PROTECT, related_name="performance_inputs", null=True, blank=True
    )
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    member_plan = models.ForeignKey("hr.MemberPlan", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    plan_version = models.ForeignKey(
        "hr.PerformancePlanVersion", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    business_period_start = models.DateField()
    business_period_end = models.DateField()
    monthly_metric = models.ForeignKey("pm.MonthlyMetric", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    # 计提前利润只可采用本项目整月的正式月结，结算日期与工资付款日期分别留在各自原单。
    profit_basis_result = models.ForeignKey("pm.MonthResult", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    target = models.ForeignKey("pm.MonthlyTarget", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    personal_gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    personal_gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    personal_settlement_value = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    personal_settlement_unit_code = models.CharField(max_length=32, null=True, blank=True)
    settlement_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    ad_spend_amount = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    target_amount = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    completion_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    rank_no = models.PositiveIntegerField(null=True, blank=True)
    rank_group_key = models.CharField(max_length=128, null=True, blank=True)
    extra_values = models.JSONField(null=True, blank=True)
    extra_source_manifest = models.JSONField(null=True, blank=True)
    confirmed_penalty_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    # 保存待补齐输入的原选项，以及用于识别同一来源重送的原始请求。
    request_snapshot = models.JSONField(default=dict)
    incomplete_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_performance_input"
        constraints = [
            models.UniqueConstraint(fields=["input_key", "revision_no"], name="hr_perf_input_key_rev"),
            models.UniqueConstraint(fields=["supersedes"], name="hr_perf_input_previous"),
            models.UniqueConstraint(
                fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"],
                name="hr_perf_input_origin_uniq",
            ),
            models.CheckConstraint(
                condition=Q(period_month__day=1, revision_no__gt=0, business_period_end__gt=F("business_period_start")),
                name="hr_perf_input_period",
            ),
            models.CheckConstraint(
                condition=~Q(status_code=RecordStatus.CONFIRMED)
                | Q(employment__isnull=False, member_plan__isnull=False, plan_version__isnull=False),
                name="hr_perf_input_confirm_sources",
            ),
            confirmation_time_constraint("hr_perf_input_confirmed"),
        ]
        indexes = [
            models.Index(fields=["employee", "period_month"], name="hr_perf_input_emp_month"),
            models.Index(fields=["member", "period_month"], name="hr_perf_input_member_month"),
            models.Index(fields=["employment", "period_month"], name="hr_perf_input_job_month"),
            models.Index(fields=["member_plan", "period_month"], name="hr_perf_input_plan_month"),
        ]


class PerformanceInputParticipant(models.Model):
    """正式时薪所采用的参与段物理版本。同一段在一个输入版本中只采用一次。"""

    performance_input = models.ForeignKey(PerformanceInput, on_delete=models.PROTECT, related_name="hour_segments")
    participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "hr_performance_input_participant"
        constraints = [
            models.UniqueConstraint(fields=["performance_input", "participant"], name="hr_perf_input_part_unique"),
        ]


class PerformanceInputSource(models.Model):
    """一条确定的个人归因、项目覆盖或品牌经营与财务采用值。"""

    class Kind(models.TextChoices):
        ATTRIBUTION = "ATTRIBUTION", "个人归因"
        DUTY_GSV = "DUTY_GSV", "部门经理确认的个人交接 GSV"
        MANAGED_SCOPE = "MANAGED_SCOPE", "管理项目覆盖"
        PROJECT_METRIC = "PROJECT_METRIC", "月度经营"
        PROJECT_TARGET = "PROJECT_TARGET", "月度目标"
        PROJECT_SETTLEMENT = "PROJECT_SETTLEMENT", "确认结款"

    created_at = models.DateTimeField(auto_now_add=True)
    performance_input = models.ForeignKey(PerformanceInput, on_delete=models.PROTECT, related_name="sources")
    source_kind_code = models.CharField(max_length=32, choices=Kind)
    attribution = models.ForeignKey(
        "pm.PerformanceAttribution", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    duty_decision = models.ForeignKey("pm.DutyGsvDecision", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    managed_project_member = models.ForeignKey(
        "pm.ProjectMember", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    covered_from = models.DateField(null=True, blank=True)
    covered_to = models.DateField(null=True, blank=True)
    monthly_metric = models.ForeignKey("pm.MonthlyMetric", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    target = models.ForeignKey("pm.MonthlyTarget", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    settlement_feedback = models.ForeignKey(
        "pm.SettlementFeedback", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    line_no = models.PositiveIntegerField()
    metric_code = models.CharField(max_length=48, null=True, blank=True)
    unit_code = models.CharField(max_length=32, null=True, blank=True)
    source_usage_key = models.CharField(max_length=128)
    adopted_value = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)

    class Meta:
        db_table = "hr_performance_input_source"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["performance_input", "line_no"], name="hr_perf_input_src_line"),
            models.UniqueConstraint(fields=["performance_input", "source_usage_key"], name="hr_perf_input_src_use"),
            models.CheckConstraint(condition=Q(line_no__gt=0), name="hr_perf_input_src_positive"),
            models.CheckConstraint(
                condition=Q(
                    source_kind_code="ATTRIBUTION", attribution__isnull=False, managed_project_member__isnull=True, duty_decision__isnull=True,
                    covered_from__isnull=True, covered_to__isnull=True, monthly_metric__isnull=True, target__isnull=True,
                    settlement_feedback__isnull=True,
                    metric_code__isnull=False, unit_code__isnull=False, adopted_value__isnull=False,
                ) | (
                    Q(attribution__isnull=True, managed_project_member__isnull=False, duty_decision__isnull=True,
                      covered_from__isnull=False, covered_to__isnull=False, covered_to__gt=F("covered_from"),
                      settlement_feedback__isnull=True)
                    & (
                        Q(source_kind_code="MANAGED_SCOPE", monthly_metric__isnull=True, target__isnull=True,
                          metric_code__isnull=True, unit_code__isnull=True, adopted_value__isnull=True)
                        | (
                            Q(metric_code__isnull=False, unit_code__isnull=False, adopted_value__isnull=False)
                            & (Q(source_kind_code="PROJECT_METRIC", monthly_metric__isnull=False, target__isnull=True)
                               | Q(source_kind_code="PROJECT_TARGET", monthly_metric__isnull=True, target__isnull=False))
                        )
                    )
                ) | Q(
                    source_kind_code="PROJECT_SETTLEMENT", settlement_feedback__isnull=False, duty_decision__isnull=True,
                    attribution__isnull=True, managed_project_member__isnull=True, monthly_metric__isnull=True,
                    target__isnull=True, covered_from__isnull=False, covered_to__isnull=False,
                    covered_to__gt=F("covered_from"), metric_code__isnull=False, metric_code__in=("project_settlement", "project_net_settlement"),
                    unit_code__isnull=False, unit_code="CNY", adopted_value__isnull=False,
                ) | Q(
                    source_kind_code="DUTY_GSV", duty_decision__isnull=False, attribution__isnull=True,
                    managed_project_member__isnull=True, monthly_metric__isnull=True, target__isnull=True,
                    settlement_feedback__isnull=True, covered_from__isnull=True, covered_to__isnull=True,
                    metric_code__isnull=False, metric_code="personal_gsv", unit_code__isnull=False, unit_code="CNY",
                    adopted_value__isnull=False,
                ),
                name="hr_perf_input_src_kind",
            ),
        ]
        indexes = [
            models.Index(fields=["attribution", "performance_input"], name="hr_perf_input_src_attr"),
            models.Index(fields=["managed_project_member", "performance_input"], name="hr_perf_input_src_member"),
        ]
