"""保存可交付项目的人员月成本和完整工资、社保来源。"""

from django.db import models
from django.db.models import Q

from apps.hr.models import HrRecord, RecordStatus, ReviewableRecord, confirmation_time_constraint


class EmployeeMonthCost(ReviewableRecord):
    """员工一个成本归属月的一版已复核成本。"""

    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="monthly_costs")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, related_name="successor", null=True, blank=True)
    currency_code = models.CharField(max_length=3, default="CNY")
    cost_basis_code = models.CharField(max_length=32)
    input_manifest_digest = models.CharField(max_length=64)
    incomplete_reason = models.TextField(null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_employee_month_cost"
        indexes = [models.Index(fields=["department", "period_month"], name="hr_cost_department_month")]
        constraints = [
            models.UniqueConstraint(fields=["employee", "period_month", "revision_no"], name="hr_cost_emp_month_rev"),
            models.CheckConstraint(
                condition=Q(period_month__day=1) & (Q(revision_no=1, supersedes__isnull=True)
                                                  | Q(revision_no__gt=1, supersedes__isnull=False)),
                name="hr_cost_revision_link",
            ),
            models.CheckConstraint(
                condition=~Q(status_code=RecordStatus.CONFIRMED) | Q(incomplete_reason__isnull=True),
                name="hr_cost_confirm_complete",
            ),
            models.CheckConstraint(condition=~Q(key_version=""), name="hr_cost_key"),
            confirmation_time_constraint("hr_cost_confirmed_time"),
        ]


class EmployeeMonthCostLine(HrRecord):
    """本成本月采用的工资来源或单位缴费的任用归集行。"""

    class Component(models.TextChoices):
        GROSS_WAGE = "GROSS_WAGE", "应发工资"
        EMPLOYER_SOCIAL = "EMPLOYER_SOCIAL", "单位社保"
        OTHER = "OTHER", "其他成本"
        CORRECTION = "CORRECTION", "跨期调整"

    employee_month_cost = models.ForeignKey(EmployeeMonthCost, on_delete=models.PROTECT, related_name="lines")
    employment = models.ForeignKey("hr.Employment", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    line_no = models.PositiveIntegerField()
    cost_component_code = models.CharField(max_length=32, choices=Component)
    payroll_record = models.ForeignKey("hr.PayrollRecord", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    social_input = models.ForeignKey("hr.SocialInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    adjustment = models.ForeignKey("hr.PayrollAdjustment", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    business_period_month = models.DateField()
    consumption_key = models.CharField(max_length=192)
    # 金额及人工社保拆分说明保留在受控密文内。
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_employee_month_cost_line"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["employee_month_cost", "line_no"], name="hr_cost_src_line"),
            models.UniqueConstraint(fields=["employee_month_cost", "consumption_key"], name="hr_cost_src_use"),
            models.CheckConstraint(condition=Q(line_no__gt=0, business_period_month__day=1), name="hr_cost_src_period"),
            models.CheckConstraint(condition=~Q(key_version=""), name="hr_cost_src_key"),
            models.CheckConstraint(
                condition=Q(cost_component_code="GROSS_WAGE", employment__isnull=False, payroll_record__isnull=False,
                            social_input__isnull=True, adjustment__isnull=True)
                | Q(cost_component_code="EMPLOYER_SOCIAL", employment__isnull=False, payroll_record__isnull=True,
                    social_input__isnull=False, adjustment__isnull=True)
                | Q(cost_component_code="CORRECTION", payroll_record__isnull=True, social_input__isnull=True, adjustment__isnull=False)
                | Q(cost_component_code="OTHER", payroll_record__isnull=True, social_input__isnull=True, adjustment__isnull=True),
                name="hr_cost_src_shape",
            ),
        ]
