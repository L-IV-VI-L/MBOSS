"""项目财务反馈与费用来源快照。"""

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Round

from .models import ConfirmableRecord, confirmation_time_constraint


class FinanceSource(ConfirmableRecord):
    """原始交付身份和冻结后的修订链。"""

    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_fingerprint = models.CharField(max_length=64)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        abstract = True


SOURCE_FIELDS = ["source_system_code", "source_record_key", "source_version_key", "source_line_key"]


class SettlementFeedback(FinanceSource):
    """财务交付的结算、开票、到账或退款事实的一版原始反馈。"""

    class Kind(models.TextChoices):
        SETTLEMENT = "SETTLEMENT", "结算"
        INVOICE = "INVOICE", "开票"
        COLLECTION = "COLLECTION", "到账"
        REFUND = "REFUND", "退款"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="settlement_feedback")
    confirmed_department = models.ForeignKey("org.Department", on_delete=models.PROTECT, null=True, related_name="+")
    feedback_key = models.CharField(max_length=128)
    business_period_month = models.DateField()
    settlement_period_month = models.DateField()
    feedback_kind_code = models.CharField(max_length=32, choices=Kind.choices)
    financial_record_key = models.CharField(max_length=128)
    related_financial_record_key = models.CharField(max_length=128, null=True, blank=True)
    recognized_income_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    settlement_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    net_settlement_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    invoice_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    collection_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    occurred_at = models.DateTimeField()

    class Meta:
        db_table = "pm_settlement_feedback"
        indexes = [models.Index(fields=["project", "business_period_month", "feedback_kind_code"], name="pm_settle_project_month_kind")]
        constraints = [
            models.UniqueConstraint(fields=["feedback_key", "revision_no"], name="pm_settle_feedback_rev"),
            models.UniqueConstraint(fields=SOURCE_FIELDS, name="pm_settle_global_source"),
            models.CheckConstraint(
                condition=Q(revision_no__gt=0, business_period_month__day=1, settlement_period_month__day=1),
                name="pm_settle_valid_periods",
            ),
            models.CheckConstraint(
                condition=Q(feedback_kind_code="SETTLEMENT", invoice_amount__isnull=True, collection_amount__isnull=True)
                | Q(feedback_kind_code="INVOICE", recognized_income_amount__isnull=True, settlement_amount__isnull=True, collection_amount__isnull=True)
                | Q(feedback_kind_code__in=("COLLECTION", "REFUND"), recognized_income_amount__isnull=True,
                    settlement_amount__isnull=True, invoice_amount__isnull=True),
                name="pm_settle_amount_kind",
            ),
            confirmation_time_constraint("pm_settle_confirmed_time"),
            models.CheckConstraint(condition=Q(net_settlement_amount__isnull=True) | Q(feedback_kind_code="SETTLEMENT"),
                                   name="pm_settle_net_kind"),
        ]


class MonthlyFinanceInput(FinanceSource):
    """项目一个业务月的一版人工或财务输入。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="monthly_finance_inputs")
    period_month = models.DateField()
    expected_collection_on = models.DateField(null=True, blank=True)
    project_penalty = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    base_cost = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    expense_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    sales_expense = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    input_note = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_monthly_finance_input"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_monthfin_project_rev"),
            models.UniqueConstraint(fields=SOURCE_FIELDS, name="pm_monthfin_global_source"),
            models.CheckConstraint(condition=Q(revision_no__gt=0, period_month__day=1), name="pm_monthfin_valid_period"),
            confirmation_time_constraint("pm_monthfin_confirmed_time"),
        ]


class ProjectRevenueEstimate(ConfirmableRecord):
    """按品牌业务月冻结一版收费分段及人工确认的预估依据。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="revenue_estimates")
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="successor")
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)
    calculation_version = models.CharField(max_length=32)
    calculation_snapshot = models.JSONField()
    estimated_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_project_revenue_estimate"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_revenue_est_project_rev"),
            models.CheckConstraint(condition=Q(revision_no__gt=0, period_month__day=1), name="pm_revenue_est_valid_period"),
            models.CheckConstraint(
                condition=Q(status_code="INCOMPLETE", estimated_amount__isnull=True)
                | Q(status_code__in=("DRAFT", "CONFIRMED"), estimated_amount__gte=0, estimated_amount__isnull=False)
                | Q(status_code="VOID"),
                name="pm_revenue_est_valid_amount",
            ),
            confirmation_time_constraint("pm_revenue_est_confirmed_time"),
        ]


class ExpenseInput(FinanceSource):
    """原始费用及其显式归属，供后续财务和分摊复核。"""

    class Category(models.TextChoices):
        TRAVEL = "TRAVEL", "差旅"
        DEPRECIATION = "DEPRECIATION", "折旧"
        ENTERTAINMENT = "ENTERTAINMENT", "招待"
        LOW_VALUE = "LOW_VALUE", "低值易耗"
        ACTOR = "ACTOR", "演员"
        PROP = "PROP", "道具"
        RENT = "RENT", "租金"
        OTHER = "OTHER", "其他"

    class Assignment(models.TextChoices):
        DIRECT = "DIRECT", "明确项目"
        SHARED = "SHARED", "共享待分摊"
        UNASSIGNED = "UNASSIGNED", "待归属"

    expense_key = models.CharField(max_length=128)
    period_month = models.DateField()
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, null=True, blank=True, related_name="expense_inputs")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    expense_category_code = models.CharField(max_length=32, choices=Category.choices)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    assignment_code = models.CharField(max_length=32, choices=Assignment.choices, default=Assignment.UNASSIGNED)
    allocation_basis = models.TextField(null=True, blank=True)
    allocation_rule_version = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "pm_expense_input"
        indexes = [
            models.Index(fields=["project", "period_month"], name="pm_expense_project_month"),
            models.Index(fields=["department", "period_month"], name="pm_expense_dept_month"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["expense_key", "revision_no"], name="pm_expense_key_rev"),
            models.UniqueConstraint(fields=SOURCE_FIELDS, name="pm_expense_global_source"),
            models.CheckConstraint(condition=Q(revision_no__gt=0, period_month__day=1), name="pm_expense_valid_period"),
            models.CheckConstraint(
                condition=Q(assignment_code="DIRECT", project__isnull=False, allocation_basis__isnull=True, allocation_rule_version__isnull=True)
                | Q(assignment_code="SHARED", project__isnull=True)
                | Q(assignment_code="UNASSIGNED", project__isnull=True, allocation_basis__isnull=True, allocation_rule_version__isnull=True),
                name="pm_expense_scope_shape",
            ),
            confirmation_time_constraint("pm_expense_confirmed_time"),
        ]


class ExpenseAllocation(ConfirmableRecord):
    """一笔共享费用在各品牌间的一版完整分摊及未分配余额。"""

    expense_root = models.ForeignKey(ExpenseInput, on_delete=models.PROTECT, related_name="allocation_versions")
    expense_input = models.ForeignKey(ExpenseInput, on_delete=models.PROTECT, related_name="allocations_adopting_version")
    origin_digest = models.CharField(max_length=64)
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="successor")
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)
    basis = models.TextField()
    shares_snapshot = models.JSONField()
    source_amount = models.DecimalField(max_digits=18, decimal_places=2)
    allocated_amount = models.DecimalField(max_digits=18, decimal_places=2)
    unallocated_amount = models.DecimalField(max_digits=18, decimal_places=2)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_expense_allocation"
        indexes = [models.Index(fields=["period_month", "status_code"], name="pm_exp_allocation_month")]
        constraints = [
            models.UniqueConstraint(fields=["expense_root", "revision_no"], name="pm_exp_allocation_revision"),
            models.UniqueConstraint(fields=["origin_digest", "revision_no"], name="pm_exp_allocation_origin"),
            models.CheckConstraint(
                condition=Q(period_month__day=1) & (
                    Q(revision_no=1, supersedes__isnull=True) | Q(revision_no__gt=1, supersedes__isnull=False)
                ), name="pm_exp_allocation_period_rev",
            ),
            models.CheckConstraint(
                condition=Q(source_amount=Round(F("allocated_amount") + F("unallocated_amount"), 2)) & (
                    Q(source_amount__gte=0, allocated_amount__gte=0, unallocated_amount__gte=0)
                    | Q(source_amount__lte=0, allocated_amount__lte=0, unallocated_amount__lte=0)
                ), name="pm_exp_allocation_balance",
            ),
            confirmation_time_constraint("pm_exp_allocation_confirmed"),
        ]
