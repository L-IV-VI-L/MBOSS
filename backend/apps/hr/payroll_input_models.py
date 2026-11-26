"""带版本和物理密文的工资标准及社保来源。"""

from django.db import models
from django.db.models import F, Q

from apps.hr.models import ReviewableRecord, confirmation_time_constraint
from apps.infra.model_base import TimestampedModel
from django.conf import settings


SOURCE_FIELDS = ("source_system_code", "source_record_key", "source_version_key", "source_line_key")


class PayrollInputSource(ReviewableRecord):
    """来源标识用于防重和复核，不保存薪资金额。"""

    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, related_name="+", null=True, blank=True)

    class Meta:
        abstract = True


class WageStandard(PayrollInputSource):
    """员工一版工资标准的来源、适用期和任用归属。"""

    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="wage_standards")
    employment = models.ForeignKey(
        "hr.Employment", on_delete=models.PROTECT, related_name="wage_standards", null=True, blank=True,
    )
    version_no = models.PositiveIntegerField()
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    # 草稿更正保留原稿，一个草稿只能有一个直接后继。工资生效区间仍由已确认前版决定。
    corrects_draft = models.OneToOneField("self", on_delete=models.PROTECT, related_name="draft_successor",
                                          null=True, blank=True)
    # 确认换版时由后继的起始日界定前版有效范围，前版原始证据仍可复核。
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True)
    currency_code = models.CharField(max_length=32, default="CNY")
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_wage_standard"
        indexes = [models.Index(fields=["employee", "valid_from"], name="hr_wstd_employee_start")]
        constraints = [
            models.UniqueConstraint(fields=["employee", "version_no"], name="hr_wstd_employee_version"),
            models.UniqueConstraint(fields=SOURCE_FIELDS, name="hr_wstd_source"),
            models.CheckConstraint(condition=Q(version_no__gt=0, currency_code="CNY"), name="hr_wstd_version_currency"),
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_to__gt=F("valid_from")), name="hr_wstd_valid_dates",
            ),
            confirmation_time_constraint("hr_wstd_confirmed"),
        ]


class WageStandardItem(TimestampedModel):
    """明细的金额仅保存在经过认证的密文中。"""

    class AttendancePolicy(models.TextChoices):
        PRORATE = "PRORATE", "按出勤折算"
        NOT_PRORATE = "NOT_PRORATE", "不随出勤折算"
        UNRESOLVED = "UNRESOLVED", "待确认"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    standard = models.ForeignKey(WageStandard, on_delete=models.PROTECT, related_name="items")
    item_code = models.CharField(max_length=32)
    item_name_snapshot = models.CharField(max_length=64)
    amount_ciphertext = models.BinaryField(editable=False)
    encryption_key_version = models.CharField(max_length=32, editable=False)
    attendance_policy_code = models.CharField(
        max_length=32, choices=AttendancePolicy.choices, default=AttendancePolicy.UNRESOLVED,
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "hr_wage_standard_item"
        constraints = [
            models.UniqueConstraint(fields=["standard", "item_code"], name="hr_wstd_item_uniq"),
            models.CheckConstraint(condition=~Q(encryption_key_version=""), name="hr_wstd_item_key"),
            models.CheckConstraint(
                condition=Q(attendance_policy_code__in=("PRORATE", "NOT_PRORATE", "UNRESOLVED")),
                name="hr_wstd_item_policy",
            ),
        ]


class SocialInput(PayrollInputSource):
    """员工人月的财务社保账单版本，确认事实与缺失值分别保留。"""

    class DetailLevel(models.TextChoices):
        TOTAL_ONLY = "TOTAL_ONLY", "仅账单合计"
        ITEMIZED = "ITEMIZED", "含账单分项"

    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="social_inputs")
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True)
    amounts_ciphertext = models.BinaryField(editable=False)
    encryption_key_version = models.CharField(max_length=32, editable=False)
    detail_level_code = models.CharField(max_length=32, choices=DetailLevel.choices, default=DetailLevel.TOTAL_ONLY)
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_social_input"
        constraints = [
            models.UniqueConstraint(fields=["employee", "period_month", "revision_no"], name="hr_soc_employee_month_rev"),
            models.UniqueConstraint(fields=SOURCE_FIELDS, name="hr_soc_source"),
            models.UniqueConstraint(fields=["supersedes"], name="hr_soc_previous"),
            models.CheckConstraint(condition=Q(period_month__day=1), name="hr_soc_month_start"),
            models.CheckConstraint(
                condition=Q(revision_no=1, supersedes__isnull=True)
                | Q(revision_no__gt=1, supersedes__isnull=False),
                name="hr_soc_revision_link",
            ),
            models.CheckConstraint(condition=Q(detail_level_code__in=("TOTAL_ONLY", "ITEMIZED")), name="hr_soc_detail_level"),
            models.CheckConstraint(condition=~Q(encryption_key_version=""), name="hr_soc_key"),
            confirmation_time_constraint("hr_soc_confirmed"),
        ]


class SocialInputItem(TimestampedModel):
    """保存真实账单的险种及缴费方，金额、基数和费率一起认证加密。"""

    class Payer(models.TextChoices):
        PERSONAL = "PERSONAL", "个人"
        EMPLOYER = "EMPLOYER", "单位"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    social_input = models.ForeignKey(SocialInput, on_delete=models.PROTECT, related_name="items")
    insurance_code = models.CharField(max_length=32)
    payer_code = models.CharField(max_length=32, choices=Payer.choices)
    amounts_ciphertext = models.BinaryField(editable=False)
    encryption_key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_social_input_item"
        constraints = [
            models.UniqueConstraint(fields=["social_input", "insurance_code", "payer_code"], name="hr_soc_item_kind_payer"),
            models.CheckConstraint(condition=Q(payer_code__in=("PERSONAL", "EMPLOYER")), name="hr_soc_item_payer"),
            models.CheckConstraint(condition=~Q(encryption_key_version=""), name="hr_soc_item_key"),
        ]
