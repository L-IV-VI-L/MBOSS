"""财务手录经营费用原单。保留凭据行和历版归属，供后续经营科目映射采用。"""
from django.conf import settings
from django.db import models
from django.db.models import Q
from apps.pm.finance_input_models import ExpenseInput


class ManualExpense(models.Model):
    class Subject(models.TextChoices):
        EQUIPMENT = "EQUIPMENT", "设备采购"
        TRAVEL = "TRAVEL", "差旅费用"
        ENTERTAINMENT = "ENTERTAINMENT", "招待费用"
        RENT_UTILITIES_RENOVATION = "RENT_UTILITIES_RENOVATION", "房租水电及装修"
        BENEFITS = "BENEFITS", "福利及补贴"
        OFFICE = "OFFICE", "办公费用"
        LIVE_PROPS_PURCHASE = "LIVE_PROPS_PURCHASE", "直播及道具采购"
        MANAGEMENT_OTHER = "MANAGEMENT_OTHER", "其他管理费用"
        DOUYIN_ADS = "DOUYIN_ADS", "千川投流"
        SALES_OTHER = "SALES_OTHER", "其他销售费用"
        HANDLING_FEE = "HANDLING_FEE", "手续费"
        FINANCIAL_INTEREST = "FINANCIAL_INTEREST", "财务利息"
        TAX_SURCHARGE = "TAX_SURCHARGE", "营业税金及附加"
        NON_OPERATING = "NON_OPERATING", "营业外支出"
        OTHER = "OTHER", "其他费用"

    class Bearer(models.TextChoices):
        PROJECT = "PROJECT", "项目承担"
        ROOMS = "ROOMS", "房租按房号分摊"
        DEPARTMENT = "DEPARTMENT", "部门承担"
        COMPANY = "COMPANY", "公司承担"
        UNASSIGNED = "UNASSIGNED", "待核归属"

    entity_name = models.CharField(max_length=128)
    voucher_no = models.CharField(max_length=128)
    voucher_line = models.PositiveIntegerField()
    period_month = models.DateField()
    expense_subject = models.CharField(max_length=32, choices=Subject.choices)
    project_detail = models.CharField(max_length=32, choices=ExpenseInput.Category.choices, blank=True)
    # 已确认的直接项目费用沿同一条凭据行入月结，换项目或转公司后旧版供追溯。
    project_expense = models.OneToOneField("pm.ExpenseInput", null=True, on_delete=models.PROTECT, related_name="manual_voucher")
    reimbursement_payment = models.ForeignKey("fin.ReimbursementPaymentLine", null=True, blank=True,
                                              on_delete=models.PROTECT, related_name="manual_versions")
    # 原单保存财务核对时采用的共享分摊，后续调整项目份额时能回查原数。
    matched_allocation = models.ForeignKey("pm.ExpenseAllocation", null=True, blank=True,
                                          on_delete=models.PROTECT, related_name="+")
    # 每个原单版本保留月内房号、承担项目版本及落分金额。空置和待定房号也进入房间总数。
    rent_rooms = models.JSONField(default=list, blank=True)
    rent_allocation = models.OneToOneField("pm.ExpenseAllocation", null=True, on_delete=models.PROTECT, related_name="rent_voucher")
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    bearer_code = models.CharField(max_length=16, choices=Bearer.choices)
    department = models.ForeignKey("org.Department", null=True, on_delete=models.PROTECT)
    project = models.ForeignKey("pm.Project", null=True, on_delete=models.PROTECT)
    department_name = models.CharField(max_length=128, blank=True)
    project_name = models.CharField(max_length=128, blank=True)
    source_reference = models.CharField(max_length=255)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", null=True, related_name="successor", on_delete=models.PROTECT)
    correction_reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, related_name="+", on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(null=True)
    voided_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "fin_manual_expense"
        constraints = [
            models.UniqueConstraint(fields=("entity_name","voucher_no","voucher_line","revision_no"), name="fin_manual_voucher_version"),
            models.CheckConstraint(condition=Q(confirmed_at__isnull=True) | Q(voided_at__isnull=True),
                                   name="fin_manual_void_unconfirmed"),
            models.CheckConstraint(condition=Q(voucher_line__gt=0, revision_no__gt=0, period_month__day=1),
                                   name="fin_manual_period_line"),
            models.CheckConstraint(condition=Q(confirmed_at__isnull=True, confirmed_by__isnull=True)
                                   | Q(confirmed_at__isnull=False, confirmed_by__isnull=False), name="fin_manual_confirmation"),
            models.CheckConstraint(condition=Q(bearer_code="PROJECT", project__isnull=False)
                                   | Q(bearer_code="DEPARTMENT", project__isnull=True, department__isnull=False)
                                   | Q(bearer_code__in=("COMPANY","UNASSIGNED","ROOMS"), project__isnull=True, department__isnull=True),
                                   name="fin_manual_bearer"),
        ]
        indexes = [models.Index(fields=("department","period_month","expense_subject"), name="fin_manual_dept_month")]
