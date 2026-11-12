"""保存绩效结果版本、实际执行组件及采用的来源。"""

from django.db import models
from django.db.models import Q

from apps.hr.models import HrRecord, RecordStatus, ReviewableRecord, confirmation_time_constraint


class PerformanceItem(ReviewableRecord):
    """一次任用和项目角色或专项的一版绩效结果。"""

    class Category(models.TextChoices):
        PROJECT_ROLE = "PROJECT_ROLE", "项目角色绩效"
        RECRUITMENT = "RECRUITMENT", "招聘绩效"
        FINANCE_REWARD = "FINANCE_REWARD", "财务奖励"
        DESIGN_FIXED = "DESIGN_FIXED", "设计固定绩效"
        PRIVATE_DOMAIN = "PRIVATE_DOMAIN", "私域绩效"
        TALENT = "TALENT", "达播绩效"
        MANUAL = "MANUAL", "人工专项绩效"

    period_month = models.DateField()
    item_key = models.CharField(max_length=64)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, related_name="successor", null=True, blank=True)
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="performance_items")
    employment = models.ForeignKey("hr.Employment", on_delete=models.PROTECT, related_name="performance_items")
    category_code = models.CharField(max_length=32, choices=Category)
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    member_plan = models.ForeignKey("hr.MemberPlan", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    plan_version = models.ForeignKey("hr.PerformancePlanVersion", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    performance_input = models.OneToOneField(
        "hr.PerformanceInput", on_delete=models.PROTECT, related_name="performance_item", null=True, blank=True,
    )
    special_event = models.OneToOneField(
        "hr.SpecialEvent", on_delete=models.PROTECT, related_name="performance_item", null=True, blank=True,
    )
    base_metric_code = models.CharField(max_length=48, null=True, blank=True)
    calculation_version = models.CharField(max_length=64)
    incomplete_reason = models.TextField(null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)
    # 个人金额和完整计算快照一并认证加密，公开字段只保存定位及复核需要的关联。
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_performance_item"
        constraints = [
            models.UniqueConstraint(fields=["item_key", "revision_no"], name="hr_perf_item_key_revision"),
            models.CheckConstraint(condition=Q(period_month__day=1, revision_no__gt=0), name="hr_perf_item_period"),
            models.CheckConstraint(
                condition=Q(category_code="PROJECT_ROLE", performance_input__isnull=False, special_event__isnull=True,
                            member_plan__isnull=False, plan_version__isnull=False)
                | (~Q(category_code="PROJECT_ROLE") & Q(performance_input__isnull=True, special_event__isnull=False,
                                                         member__isnull=True, member_plan__isnull=True, plan_version__isnull=True)),
                name="hr_perf_item_source_shape",
            ),
            confirmation_time_constraint("hr_perf_item_confirmed_time"),
        ]
        indexes = [
            models.Index(fields=["employee", "period_month", "category_code"], name="hr_perf_item_emp_month"),
            models.Index(fields=["employment", "period_month"], name="hr_perf_item_job_month"),
            models.Index(fields=["member", "period_month"], name="hr_perf_item_member_month"),
            models.Index(fields=["member_plan", "period_month"], name="hr_perf_item_plan_month"),
        ]


class PerformanceItemComponent(HrRecord):
    """冻结一次计算项的规则、输入、参数、原值和落分结果。"""

    class Status(models.TextChoices):
        CALCULATED = "CALCULATED", "已计算"
        INCOMPLETE = "INCOMPLETE", "待补齐"
        ERROR = "ERROR", "计算错误"
        SKIPPED = "SKIPPED", "未采用"

    performance_item = models.ForeignKey(PerformanceItem, on_delete=models.PROTECT, related_name="components")
    component = models.ForeignKey("hr.PerformancePlanComponent", on_delete=models.PROTECT, related_name="+")
    execution_order = models.PositiveIntegerField()
    status_code = models.CharField(max_length=32, choices=Status)
    failure_detail = models.TextField(null=True, blank=True)
    execution_digest = models.CharField(max_length=64)
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_performance_item_component"
        ordering = ["execution_order"]
        constraints = [
            models.UniqueConstraint(fields=["performance_item", "component"], name="hr_perf_comp_item_component"),
            models.UniqueConstraint(fields=["performance_item", "execution_order"], name="hr_perf_comp_item_order"),
            models.CheckConstraint(condition=Q(execution_order__gt=0), name="hr_perf_comp_positive_order"),
        ]


class PerformanceItemSource(HrRecord):
    """连接采用的权威来源，输入行已提供归因的完整消费路径。"""

    class Kind(models.TextChoices):
        INPUT = "INPUT", "绩效输入"
        ATTRIBUTION = "ATTRIBUTION", "个人归因"
        ADJUSTMENT = "ADJUSTMENT", "工资调整"

    performance_item = models.ForeignKey(PerformanceItem, on_delete=models.PROTECT, related_name="sources")
    line_no = models.PositiveIntegerField()
    source_kind_code = models.CharField(max_length=32, choices=Kind)
    performance_input = models.ForeignKey("hr.PerformanceInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    attribution = models.ForeignKey("pm.PerformanceAttribution", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    adjustment = models.ForeignKey("hr.PayrollAdjustment", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    source_usage_key = models.CharField(max_length=128)

    class Meta:
        db_table = "hr_performance_item_source"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["performance_item", "line_no"], name="hr_perf_item_src_line"),
            models.UniqueConstraint(fields=["performance_item", "source_usage_key"], name="hr_perf_item_src_usage"),
            models.CheckConstraint(condition=Q(line_no__gt=0), name="hr_perf_item_src_positive"),
            models.CheckConstraint(
                condition=Q(source_kind_code="INPUT", performance_input__isnull=False, attribution__isnull=True, adjustment__isnull=True)
                | Q(source_kind_code="ATTRIBUTION", performance_input__isnull=True, attribution__isnull=False, adjustment__isnull=True)
                | Q(source_kind_code="ADJUSTMENT", performance_input__isnull=True, attribution__isnull=True, adjustment__isnull=False),
                name="hr_perf_item_src_shape",
            ),
        ]
