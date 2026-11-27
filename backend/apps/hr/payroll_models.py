"""按任用保存工资批次、明细、调整及财务反馈版本。"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.hr.attendance_models import AttendanceSourceFields
from apps.hr.models import HrRecord, RecordStatus, ReviewableRecord, confirmation_time_constraint


class PayrollBatch(ReviewableRecord):
    """同一个工资批次代码的一版核算范围。"""

    class Kind(models.TextChoices):
        REGULAR = "REGULAR", "月度核算"
        SUPPLEMENT = "SUPPLEMENT", "补差"
        ADHOC = "ADHOC", "独立核算"

    batch_code = models.CharField(max_length=32)
    batch_kind_code = models.CharField(max_length=32, choices=Kind)
    period_month = models.DateField()
    business_period_start = models.DateField()
    business_period_end = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, related_name="successor", null=True, blank=True)
    calculation_version = models.CharField(max_length=64)
    input_manifest_digest = models.CharField(max_length=64, blank=True)
    change_reason = models.TextField(blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        db_table = "hr_payroll_batch"
        indexes = [models.Index(fields=["period_month", "status_code"], name="hr_pay_batch_month_state")]
        constraints = [
            models.UniqueConstraint(fields=["batch_code", "revision_no"], name="hr_pay_batch_code_rev"),
            models.CheckConstraint(condition=Q(period_month__day=1, business_period_end__gt=F("business_period_start")), name="hr_pay_batch_period"),
            models.CheckConstraint(condition=Q(closed_at__isnull=True) | Q(status_code=RecordStatus.CONFIRMED), name="hr_pay_batch_closed"),
            confirmation_time_constraint("hr_pay_batch_confirmed"),
        ]


class EncryptedPayrollAmounts(models.Model):
    """业务密钥版本与认证密文，金额及敏感计算依据不落明文列。"""

    amount_ciphertext = models.BinaryField(null=True, editable=False)
    key_version = models.CharField(max_length=32, blank=True, editable=False)

    class Meta:
        abstract = True


class PayrollRecord(EncryptedPayrollAmounts, ReviewableRecord):
    """工资批次中的任用结果，应发与实发分别确认。"""

    batch = models.ForeignKey(PayrollBatch, on_delete=models.PROTECT, related_name="records")
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="payroll_records")
    employment = models.ForeignKey("hr.Employment", on_delete=models.PROTECT, related_name="payroll_records", null=True, blank=True)
    assignment = models.ForeignKey("hr.Assignment", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    attendance_month = models.ForeignKey("hr.AttendanceMonth", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    social_input = models.ForeignKey("hr.SocialInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    adopted_tax = models.ForeignKey("hr.TaxInput", on_delete=models.PROTECT, related_name="adopted_by", null=True, blank=True)
    employee_no_snapshot = models.CharField(max_length=128, null=True, blank=True)
    employee_name_snapshot = models.CharField(max_length=64)
    department_name_snapshot = models.CharField(max_length=128, blank=True)
    position_grade_level_snapshot = models.IntegerField(null=True, blank=True)
    currency_code = models.CharField(max_length=3, default="CNY")
    incomplete_reason = models.TextField(blank=True)
    gross_fingerprint = models.CharField(max_length=64, blank=True)
    gross_confirmed_at = models.DateTimeField(null=True, blank=True)
    gross_confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    net_ciphertext = models.BinaryField(null=True, editable=False)
    net_key_version = models.CharField(max_length=32, blank=True, editable=False)

    class Meta:
        db_table = "hr_payroll_record"
        indexes = [models.Index(fields=["employee", "batch"], name="hr_pay_record_employee_batch"),
                   models.Index(fields=["department", "batch"], name="hr_pay_record_dept_batch")]
        constraints = [
            models.UniqueConstraint(fields=["batch", "employment"], name="hr_pay_record_employment"),
            models.CheckConstraint(condition=Q(employment__isnull=True, employee_no_snapshot__isnull=True)
                | Q(employment__isnull=False, employee_no_snapshot__isnull=False), name="hr_pay_record_identity"),
            models.CheckConstraint(condition=Q(gross_confirmed_at__isnull=True)
                | (Q(employment__isnull=False, amount_ciphertext__isnull=False) & ~Q(gross_fingerprint="")), name="hr_pay_record_gross"),
            models.CheckConstraint(condition=~Q(status_code=RecordStatus.CONFIRMED)
                | Q(gross_confirmed_at__isnull=False, adopted_tax__isnull=False, social_input__isnull=False,
                    net_ciphertext__isnull=False), name="hr_pay_record_net"),
            confirmation_time_constraint("hr_pay_record_confirmed"),
        ]


class PayrollAdjustment(EncryptedPayrollAmounts, AttendanceSourceFields, ReviewableRecord):
    """以明确来源确认奖扣，支持同一事项追加更正。"""

    class Category(models.TextChoices):
        REWARD = "REWARD", "奖励"
        PENALTY = "PENALTY", "扣罚"
        OTHER_PENALTY = "OTHER_PENALTY", "其他扣罚"
        BUSINESS = "BUSINESS", "经营调整"
        CORRECTION = "CORRECTION", "历史补差"

    adjustment_key = models.CharField(max_length=128)
    manual_result = models.ForeignKey(
        "hr.PerformanceItem", on_delete=models.PROTECT, null=True, blank=True, related_name="manual_adjustments",
    )
    manual_department = models.ForeignKey(
        "org.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    employment = models.ForeignKey("hr.Employment", on_delete=models.PROTECT, related_name="payroll_adjustments")
    period_month = models.DateField()
    adjustment_category_code = models.CharField(max_length=32, choices=Category)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, related_name="successor", null=True, blank=True)
    original_payroll_record = models.ForeignKey(PayrollRecord, on_delete=models.PROTECT, related_name="corrections", null=True, blank=True)
    original_performance_line = models.ForeignKey(
        "hr.PayrollLine", on_delete=models.PROTECT, related_name="performance_corrections", null=True, blank=True,
    )
    revised_performance_item = models.ForeignKey(
        "hr.PerformanceItem", on_delete=models.PROTECT, related_name="+", null=True, blank=True,
    )
    special_event = models.ForeignKey("hr.SpecialEvent", on_delete=models.PROTECT, related_name="payroll_adjustments", null=True, blank=True)
    violation_party = models.ForeignKey("pm.ViolationParty", on_delete=models.PROTECT, related_name="payroll_adjustments", null=True, blank=True)
    reason = models.TextField()

    class Meta:
        db_table = "hr_payroll_adjustment"
        constraints = [
            models.UniqueConstraint(fields=["adjustment_key", "revision_no"], name="hr_pay_adjustment_revision"),
            models.UniqueConstraint(fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"],
                name="hr_pay_adjustment_source"),
            models.CheckConstraint(condition=Q(period_month__day=1, revision_no__gt=0), name="hr_pay_adjustment_period"),
            models.CheckConstraint(condition=Q(special_event__isnull=True) | Q(violation_party__isnull=True), name="hr_pay_adjustment_fact"),
            models.CheckConstraint(
                condition=Q(original_performance_line__isnull=True, revised_performance_item__isnull=True)
                | Q(original_performance_line__isnull=False, revised_performance_item__isnull=False,
                    original_payroll_record__isnull=False, adjustment_category_code="CORRECTION",
                    special_event__isnull=True, violation_party__isnull=True),
                name="hr_pay_adjustment_delta_shape",
            ),
            models.UniqueConstraint(fields=["original_performance_line", "revised_performance_item"], name="hr_pay_adjustment_delta_origin"),
            models.CheckConstraint(
                condition=Q(manual_result__isnull=True) | (
                    Q(source_system_code="HR_MANUAL_PERFORMANCE", created_by__isnull=False)
                    & (~Q(status_code="CONFIRMED") | (Q(confirmed_by__isnull=False) & ~Q(confirmed_by=F("created_by"))))
                ),
                name="hr_manual_adjustment_review",
            ),
            confirmation_time_constraint("hr_pay_adjustment_confirmed"),
        ]


class PayrollLine(EncryptedPayrollAmounts, HrRecord):
    """工资单的逐项金额及原始来源引用。"""

    payroll_record = models.ForeignKey(PayrollRecord, on_delete=models.PROTECT, related_name="lines")
    line_no = models.PositiveIntegerField()
    line_code = models.CharField(max_length=32)
    wage_standard = models.ForeignKey("hr.WageStandard", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    performance_item = models.ForeignKey("hr.PerformanceItem", on_delete=models.PROTECT, related_name="payroll_lines", null=True, blank=True)
    adjustment = models.ForeignKey(PayrollAdjustment, on_delete=models.PROTECT, related_name="payroll_lines", null=True, blank=True)
    source_snapshot = models.JSONField(default=dict)

    class Meta:
        db_table = "hr_payroll_line"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["payroll_record", "line_no"], name="hr_pay_line_unique"),
            models.UniqueConstraint(fields=["payroll_record", "performance_item"], name="hr_pay_line_performance"),
            models.UniqueConstraint(fields=["payroll_record", "adjustment"], name="hr_pay_line_adjustment"),
        ]


class PayrollFeedback(EncryptedPayrollAmounts, AttendanceSourceFields, ReviewableRecord):
    """财务反馈使用外部稳定来源和对应的工资版本。"""

    payroll_record = models.ForeignKey(PayrollRecord, on_delete=models.PROTECT, related_name="%(class)s_entries")
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, related_name="successor", null=True, blank=True)
    correction_reason = models.TextField(blank=True)

    class Meta:
        abstract = True


class TaxInput(PayrollFeedback):
    """对已冻结应发版本的已确认税额回填。"""

    gross_fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "hr_tax_input"
        constraints = [
            models.UniqueConstraint(fields=["payroll_record", "revision_no"], name="hr_tax_payroll_revision"),
            models.UniqueConstraint(fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"], name="hr_tax_origin_unique"),
            confirmation_time_constraint("hr_tax_confirmed_time"),
        ]


class PaymentFeedback(PayrollFeedback):
    """财务已处理的付款结果，只保存实际状态和来源。"""

    class Result(models.TextChoices):
        RECEIVED = "RECEIVED", "已接收"
        SUBMITTED = "SUBMITTED", "已提交"
        PAID = "PAID", "已付款"
        FAILED = "FAILED", "付款失败"

    payment_status_code = models.CharField(max_length=32, choices=Result)
    occurred_at = models.DateTimeField()

    class Meta:
        db_table = "hr_payment_feedback"
        constraints = [
            models.UniqueConstraint(fields=["payroll_record", "revision_no"], name="hr_payment_payroll_revision"),
            models.UniqueConstraint(fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"], name="hr_payment_origin_unique"),
            confirmation_time_constraint("hr_payment_confirmed_time"),
        ]
