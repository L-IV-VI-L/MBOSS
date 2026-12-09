"""财务业务单据、报销明细及可按日期回放的核销流水。"""

from django.db import models
from .bank_models import BankEntry, BankClaim
from .daily_models import CashDay, CashDebit, CollectionTouch, InvoiceApplication, InvoiceHandover, PaymentPlan
from .statement_models import FinancialStatement
from django.db.models import F, Q

from apps.infra.model_base import TimestampedModel
from apps.pm.models import ConfirmationStatus, ConfirmableRecord, ProjectRecord, confirmation_time_constraint


class Receivable(ConfirmableRecord):
    """一张单项目正式应收，或一笔保留原账龄信息的期初未清项。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("pm.Client", on_delete=models.PROTECT, related_name="+")
    settlement_feedback = models.ForeignKey("pm.SettlementFeedback", on_delete=models.PROTECT, null=True, blank=True,
                                            related_name="+")
    receivable_no = models.CharField(max_length=128)
    recognized_on = models.DateField(null=True, blank=True)
    due_on = models.DateField(null=True, blank=True)
    business_period_month = models.DateField(null=True, blank=True)
    opening_as_of = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency_code = models.CharField(max_length=3, default="CNY")
    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128, null=True, blank=True)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "fin_receivable"
        indexes = [models.Index(fields=["project", "status_code", "due_on"], name="fin_ar_project_due")]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_system_code", "source_record_key", "source_line_key"],
                name="fin_ar_project_source",
            ),
            models.CheckConstraint(condition=Q(amount__gt=0, currency_code="CNY"), name="fin_ar_amount_currency"),
            models.CheckConstraint(
                condition=Q(status_code__in=("INCOMPLETE", "DRAFT", "CONFIRMED", "VOID")),
                name="fin_ar_valid_state",
            ),
            models.CheckConstraint(
                condition=~Q(status_code="CONFIRMED")
                | Q(recognized_on__isnull=False, due_on__isnull=False, source_record_key__isnull=False),
                name="fin_ar_confirm_required",
            ),
            models.CheckConstraint(condition=Q(opening_as_of__isnull=True) | Q(recognized_on__isnull=True)
                                   | Q(opening_as_of__gte=F("recognized_on")), name="fin_ar_opening_order"),
            models.CheckConstraint(condition=Q(business_period_month__isnull=True) | Q(business_period_month__day=1),
                                   name="fin_ar_business_month"),
            confirmation_time_constraint("fin_ar_confirm_time"),
        ]


class ReceivableAllocation(ProjectRecord):
    """核销及冲回在确认事务内追加，保留采用的到账和退款版本。"""

    class Kind(models.TextChoices):
        ALLOCATE = "ALLOCATE", "核销"
        REVERSE = "REVERSE", "冲回"

    receivable = models.ForeignKey(Receivable, on_delete=models.PROTECT, related_name="movements")
    receipt = models.ForeignKey("pm.SettlementFeedback", on_delete=models.PROTECT, related_name="+")
    refund = models.ForeignKey("pm.SettlementFeedback", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    original = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="reversals")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    effective_on = models.DateField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "fin_receivable_allocation"
        indexes = [models.Index(fields=["receivable", "effective_on"], name="fin_ar_move_effective")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="fin_ar_move_positive"),
            models.CheckConstraint(
                condition=Q(kind="ALLOCATE", original__isnull=True, refund__isnull=True)
                | Q(kind="REVERSE", original__isnull=False),
                name="fin_ar_move_reference",
            ),
        ]


class ReimbursementCategory(models.TextChoices):
    LABOR = "LABOR", "人工成本"
    BUSINESS = "BUSINESS", "主营业务成本"
    MANAGEMENT = "MANAGEMENT", "管理费用"
    SALES = "SALES", "销售费用"
    FINANCIAL = "FINANCIAL", "财务费用"
    TAX = "TAX", "营业税及附加"
    NON_OPERATING = "NON_OPERATING", "营业外支出"


class ReimbursementSubcategory(models.TextChoices):
    EQUIPMENT = "EQUIPMENT", "设备采购"
    TRAVEL = "TRAVEL", "差旅费用"
    OFFICE = "OFFICE", "办公费用"
    ENTERTAINMENT = "ENTERTAINMENT", "招待费用"
    RENT_UTILITIES = "RENT_UTILITIES", "房租及水电"
    BENEFITS = "BENEFITS", "福利及补贴"
    ALLOCATION_DEPRECIATION = "ALLOCATION_DEPRECIATION", "分摊及设备折旧"
    LIVE_SUPPLIES = "LIVE_SUPPLIES", "直播耗材采购"
    # 原图列出的综合科目单独编码，使历史房租水电及直播耗材仍可按原义回查。
    RENT_UTILITIES_RENOVATION = "RENT_UTILITIES_RENOVATION", "房租水电及装修"
    LIVE_PROPS_PURCHASE = "LIVE_PROPS_PURCHASE", "直播及道具采购"
    HANDLING_FEE = "HANDLING_FEE", "手续费"
    FINANCIAL_INTEREST = "FINANCIAL_INTEREST", "财务利息"
    OTHER = "OTHER", "其他费用"


REIMBURSEMENT_CATEGORY_CHOICES = ReimbursementCategory.choices
REIMBURSEMENT_SUBCATEGORY_CHOICES = ReimbursementSubcategory.choices


class ExpenseState(models.TextChoices):
    DRAFT = "DRAFT", "草稿"
    DEPARTMENT = "DEPARTMENT", "待部门经理审批"
    LEADER = "LEADER", "待分管领导审批"
    FINANCE = "FINANCE", "待财务审批"
    GENERAL = "GENERAL", "待总经理审批"
    RETURNED = "RETURNED", "已退回"
    APPROVED = "APPROVED", "已批准"
    DISCARDED = "DISCARDED", "已删除草稿"


class Reimbursement(ProjectRecord):
    """费用报销录入草稿，凭证身份及明细总额由录入服务确定。"""

    company_name = models.CharField(max_length=128)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    department_name_snapshot = models.CharField(max_length=64)
    applicant = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="+")
    applicant_name_snapshot = models.CharField(max_length=64)
    reimbursement_date = models.DateField()
    voucher_no = models.CharField(max_length=128)
    voucher_identity = models.CharField(max_length=64, unique=True)
    attachment_count = models.PositiveIntegerField(default=0)
    over_budget_reason = models.TextField(blank=True, default="")
    total_amount = models.DecimalField(max_digits=18, decimal_places=2)
    status_code = models.CharField(max_length=32, choices=ExpenseState.choices, default=ExpenseState.DRAFT)
    approval_round = models.PositiveIntegerField(default=0)
    request_key = models.CharField(max_length=64, unique=True)
    request_fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "fin_reimbursement"
        constraints = [
            models.CheckConstraint(condition=Q(total_amount__gt=0), name="fin_reimbursement_total_positive"),
            models.CheckConstraint(condition=Q(status_code__in=ExpenseState.values), name="fin_expense_workflow_state"),
        ]


class ReimbursementLine(TimestampedModel):
    """报销单的一条费用与录入时的预算参考值。"""

    reimbursement = models.ForeignKey(Reimbursement, on_delete=models.PROTECT, related_name="lines")
    line_no = models.PositiveIntegerField()
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    project_name_snapshot = models.CharField(max_length=128, null=True, blank=True)
    category_code = models.CharField(max_length=32, choices=REIMBURSEMENT_CATEGORY_CHOICES)
    subcategory_code = models.CharField(max_length=32, choices=REIMBURSEMENT_SUBCATEGORY_CHOICES)
    description = models.TextField(blank=True, default="")
    invoice_count = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    month_reimbursement_total = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    month_budget = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    used_budget = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    remark = models.TextField(blank=True, default="")

    class Meta:
        db_table = "fin_reimbursement_line"
        ordering = ("line_no",)
        constraints = [
            models.UniqueConstraint(fields=["reimbursement", "line_no"], name="fin_reimbursement_line_order"),
            models.CheckConstraint(condition=Q(line_no__gte=1, line_no__lte=100), name="fin_reimbursement_line_range"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="fin_reimbursement_line_positive"),
        ]


class FinancialAction(ProjectRecord):
    """保存请求身份和审批时的单据快照，重提后保留原轮次。"""

    resource = models.CharField(max_length=64)
    object_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=48)
    request_key = models.CharField(max_length=64, unique=True)
    fingerprint = models.CharField(max_length=64)
    round_no = models.PositiveIntegerField(default=0)
    from_state = models.CharField(max_length=32)
    to_state = models.CharField(max_length=32)
    reason = models.TextField(blank=True)
    snapshot = models.JSONField(default=dict)

    class Meta:
        db_table = "fin_document_action"
        indexes = [models.Index(fields=("resource", "object_id", "id"), name="fin_action_doc_history")]


class ReceivableCorrection(ProjectRecord):
    """已确认应收的本金纠错，按生效日核对历史余额，原额始终保留。"""

    receivable = models.ForeignKey(Receivable, on_delete=models.PROTECT, related_name="corrections")
    event = models.OneToOneField(FinancialAction, on_delete=models.PROTECT)
    effective_on = models.DateField()
    corrected_amount = models.DecimalField(max_digits=18, decimal_places=2)
    delta = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        db_table = "fin_receivable_correction"
        indexes = [models.Index(fields=("receivable", "effective_on", "id"), name="fin_ar_correct_date")]


# Django 在载入财务应用模型时一并注册开票及原件模型。
from .invoice_models import Invoice, InvoiceOriginal  # noqa: E402,F401
from .payment_models import ReimbursementPaymentLine  # noqa: E402,F401
from .manual_expense_models import ManualExpense  # noqa: E402,F401


class OperatingExpenseMapping(ProjectRecord):
    """某个凭据主体和原科目的归类决定。版本只追加，生效月决定哪期取用。"""

    entity_name = models.CharField(max_length=128)
    entity_key = models.CharField(max_length=64)
    source_key = models.CharField(max_length=96)
    effective_month = models.DateField()
    item_code = models.CharField(max_length=32, blank=True)
    revision_no = models.PositiveIntegerField()
    reason = models.CharField(max_length=255)
    request_key = models.CharField(max_length=64, unique=True)

    class Meta:
        db_table = "fin_operating_expense_mapping"
        constraints = [
            models.UniqueConstraint(fields=("entity_key","source_key","revision_no"), name="fin_map_origin_revision"),
            models.CheckConstraint(condition=Q(effective_month__day=1,revision_no__gt=0), name="fin_map_month_revision"),
        ]
        indexes = [models.Index(fields=("entity_key","source_key","effective_month","revision_no"), name="fin_map_effective")]


class CompanyOperatingReport(ProjectRecord):
    """全项目经营月报。每次出表保留时点、汇总和当时采用的原单版本。"""

    period_month = models.DateField()
    revision_no = models.PositiveIntegerField()
    source_digest = models.CharField(max_length=64)
    snapshot = models.JSONField()
    reason = models.CharField(max_length=255)

    class Meta:
        db_table = "fin_company_operating_report"
        constraints = [
            models.UniqueConstraint(fields=("period_month","revision_no"), name="fin_company_monthrev"),
            models.CheckConstraint(condition=Q(period_month__day=1,revision_no__gt=0), name="fin_company_period"),
        ]


class CommissionCostAssignment(ProjectRecord):
    """财务逐笔选定的利润提成人工成本月。每次更正追加原单版本。"""

    item = models.ForeignKey("hr.PerformanceItem", on_delete=models.PROTECT, related_name="cost_assignments")
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="+")
    item_key = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    supersedes = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="successor")
    performance_month = models.DateField()
    confirmation_month = models.DateField()
    cost_month = models.DateField()
    # 未付款时允许先定成本月，后来发薪的实际月份可沿工资行查询付款回执。
    payment = models.ForeignKey("hr.PaymentFeedback", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        db_table = "fin_commission_cost_assignment"
        constraints = [
            models.UniqueConstraint(fields=("item_key", "revision"), name="fin_commission_cost_rev"),
            models.CheckConstraint(condition=models.Q(revision__gte=1, performance_month__day=1,
                confirmation_month__day=1, cost_month__day=1), name="fin_commission_cost_months"),
        ]
        indexes = [models.Index(fields=("project", "cost_month"), name="fin_commission_project_month")]
