"""项目月度经营结果与冻结的来源明细。"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.infra.model_base import TimestampedModel
from apps.pm.models import ConfirmationStatus, ConfirmableRecord, confirmation_time_constraint


class MonthResult(ConfirmableRecord):
    """一次项目月度核算的采用口径、结果及来源版本。"""

    class Basis(models.TextChoices):
        ESTIMATE = "ESTIMATE", "暂估"
        CONFIRMED = "CONFIRMED", "确认来源"
        INCOMPLETE = "INCOMPLETE", "待补全"

    class IncomeBasis(models.TextChoices):
        ESTIMATED = "ESTIMATED", "预估收入"
        RECOGNIZED = "RECOGNIZED", "确认收入"
        UNRESOLVED = "UNRESOLVED", "待核实"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="month_results")
    project_version = models.ForeignKey("pm.ProjectVersion", on_delete=models.PROTECT, related_name="+")
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True)
    current_month_metric = models.ForeignKey("pm.MonthlyMetric", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    previous_month_metric = models.ForeignKey("pm.MonthlyMetric", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    finance_input = models.ForeignKey("pm.MonthlyFinanceInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    allocation_batch = models.ForeignKey("pm.LaborAllocationBatch", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    result_basis_code = models.CharField(max_length=32, choices=Basis.choices, default=Basis.INCOMPLETE)
    income_basis_code = models.CharField(max_length=32, choices=IncomeBasis.choices, default=IncomeBasis.UNRESOLVED)
    settlement_estimate = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    estimated_income_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    recognized_income_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    selected_income_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    business_cost = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    labor_cost = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    precommission_profit = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    management_cost = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    sales_expense = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    total_cost = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    profit_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    calculation_version = models.CharField(max_length=64)
    calculation_snapshot = models.JSONField()
    incomplete_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_month_result"
        indexes = [models.Index(fields=["period_month", "result_basis_code"], name="pm_mresult_month_basis")]
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_mresult_project_rev"),
            models.UniqueConstraint(fields=["supersedes"], name="pm_mresult_previous"),
            models.CheckConstraint(condition=Q(period_month__day=1), name="pm_mresult_month_start"),
            models.CheckConstraint(
                condition=Q(revision_no=1, supersedes__isnull=True) | Q(revision_no__gt=1, supersedes__isnull=False),
                name="pm_mresult_revision_link",
            ),
            models.CheckConstraint(
                condition=~Q(status_code=ConfirmationStatus.CONFIRMED)
                | Q(result_basis_code="CONFIRMED", selected_income_amount__isnull=False, total_cost__isnull=False, profit_amount__isnull=False),
                name="pm_mresult_confirmed_values",
            ),
            confirmation_time_constraint("pm_mresult_confirmed_time"),
        ]


class MonthResultSource(TimestampedModel):
    """结果实际消费的单个来源版本与用途。"""

    class Kind(models.TextChoices):
        TERMS = "TERMS", "项目条款"
        SETTLEMENT = "SETTLEMENT", "结算确认"
        MONTHLY_FINANCE = "MONTHLY_FINANCE", "月度费用来源"
        EXPENSE = "EXPENSE", "项目费用"
        SHARED_EXPENSE = "SHARED_EXPENSE", "共享费用分摊"
        LABOR = "LABOR", "人工分摊"

    class Component(models.TextChoices):
        BASE_FEE = "BASE_FEE", "基础服务费"
        COMMISSION = "COMMISSION", "佣金"
        RECOGNIZED_INCOME = "RECOGNIZED_INCOME", "确认收入"
        BUSINESS_COST = "BUSINESS_COST", "主营成本"
        LABOR_COST = "LABOR_COST", "人工成本"
        MANAGEMENT_COST = "MANAGEMENT_COST", "管理费用"
        SALES_COST = "SALES_COST", "销售费用"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    result = models.ForeignKey(MonthResult, on_delete=models.PROTECT, related_name="sources")
    line_no = models.PositiveIntegerField()
    source_kind_code = models.CharField(max_length=32, choices=Kind.choices)
    terms = models.ForeignKey("pm.ProjectTerms", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    settlement_feedback = models.ForeignKey("pm.SettlementFeedback", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    monthly_finance_input = models.ForeignKey("pm.MonthlyFinanceInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    expense_input = models.ForeignKey("pm.ExpenseInput", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    expense_allocation = models.ForeignKey("pm.ExpenseAllocation", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    labor_allocation = models.ForeignKey("pm.LaborAllocation", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    component_code = models.CharField(max_length=32, choices=Component.choices)
    segment_start = models.DateField(null=True, blank=True)
    segment_end = models.DateField(null=True, blank=True)
    allocation_ratio = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    used_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    consumption_key = models.CharField(max_length=192)
    basis_snapshot = models.JSONField()

    class Meta:
        db_table = "pm_month_result_source"
        constraints = [
            models.UniqueConstraint(fields=["result", "line_no"], name="pm_mresult_source_line"),
            models.UniqueConstraint(fields=["result", "consumption_key"], name="pm_mresult_source_use"),
            models.CheckConstraint(condition=Q(line_no__gt=0), name="pm_mresult_source_positive"),
            models.CheckConstraint(
                condition=Q(segment_start__isnull=True, segment_end__isnull=True)
                | Q(segment_start__isnull=False, segment_end__isnull=False, segment_end__gt=F("segment_start")),
                name="pm_mresult_source_dates",
            ),
            models.CheckConstraint(
                condition=(
                    Q(source_kind_code="TERMS", terms__isnull=False, settlement_feedback__isnull=True,
                      monthly_finance_input__isnull=True, expense_input__isnull=True, labor_allocation__isnull=True,
                      component_code__in=("BASE_FEE", "COMMISSION"))
                    | Q(source_kind_code="SETTLEMENT", terms__isnull=True, settlement_feedback__isnull=False,
                        monthly_finance_input__isnull=True, expense_input__isnull=True, labor_allocation__isnull=True,
                        component_code="RECOGNIZED_INCOME")
                    | Q(source_kind_code="MONTHLY_FINANCE", terms__isnull=True, settlement_feedback__isnull=True,
                        monthly_finance_input__isnull=False, expense_input__isnull=True, labor_allocation__isnull=True,
                        component_code__in=("BUSINESS_COST", "SALES_COST"))
                    | Q(source_kind_code="EXPENSE", terms__isnull=True, settlement_feedback__isnull=True,
                        monthly_finance_input__isnull=True, expense_input__isnull=False, labor_allocation__isnull=True,
                        component_code__in=("BUSINESS_COST", "MANAGEMENT_COST", "SALES_COST"))
                    | Q(source_kind_code="LABOR", terms__isnull=True, settlement_feedback__isnull=True,
                        monthly_finance_input__isnull=True, expense_input__isnull=True, labor_allocation__isnull=False,
                        component_code="LABOR_COST", used_amount__isnull=True)
                ) & Q(expense_allocation__isnull=True) | Q(
                    source_kind_code="SHARED_EXPENSE", expense_input__isnull=False, expense_allocation__isnull=False,
                    terms__isnull=True, settlement_feedback__isnull=True, monthly_finance_input__isnull=True,
                    labor_allocation__isnull=True, used_amount__isnull=False,
                    component_code__in=("BUSINESS_COST", "MANAGEMENT_COST", "SALES_COST"),
                ),
                name="pm_mresult_source_kind",
            ),
        ]
