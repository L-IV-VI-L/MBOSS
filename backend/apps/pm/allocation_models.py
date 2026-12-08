"""跨项目人工成本分摊批次、来源和受保护明细。"""

from django.db import models
from django.db.models import Q

from apps.hr.services.payroll_crypto import open_payroll_payload
from kit.money import d

from .models import ConfirmableRecord, ProjectRecord, confirmation_time_constraint


class LaborAllocationBatch(ConfirmableRecord):
    """成本月的一组共同核对的分摊结果。"""

    class Coverage(models.TextChoices):
        COMPANY = "COMPANY", "公司"
        DEPARTMENT = "DEPARTMENT", "部门"

    period_month = models.DateField()
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="successor")
    batch_code = models.CharField(max_length=64)
    rule_version = models.CharField(max_length=64)
    coverage_code = models.CharField(max_length=32, choices=Coverage.choices)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    coverage_snapshot = models.JSONField()
    source_cost_total = models.DecimalField(max_digits=18, decimal_places=2)
    allocated_total = models.DecimalField(max_digits=18, decimal_places=2)
    unallocated_total = models.DecimalField(max_digits=18, decimal_places=2)
    rounding_difference = models.DecimalField(max_digits=18, decimal_places=2)
    input_manifest_digest = models.CharField(max_length=64)
    change_reason = models.TextField(null=True, blank=True)
    request_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "pm_labor_allocation_batch"
        indexes = [models.Index(fields=["period_month", "status_code"], name="pm_labor_batch_month_status")]
        constraints = [
            models.UniqueConstraint(fields=["batch_code", "revision_no"], name="pm_labor_batch_code_rev"),
            models.CheckConstraint(condition=Q(period_month__day=1, revision_no__gt=0), name="pm_labor_batch_period"),
            models.CheckConstraint(
                condition=Q(coverage_code="COMPANY", department__isnull=True) | Q(coverage_code="DEPARTMENT", department__isnull=False),
                name="pm_labor_batch_scope",
            ),
            models.CheckConstraint(condition=~Q(key_version=""), name="pm_labor_batch_key"),
            confirmation_time_constraint("pm_labor_batch_confirmed"),
        ]


class LaborAllocationSource(ProjectRecord):
    """固定某一员工成本版本及其逐人核对金额。"""

    class Group(models.TextChoices):
        HOST = "HOST", "主播"
        PM = "PM", "PM"
        CONTROLLER = "CONTROLLER", "场控"
        CONTENT = "CONTENT", "内容"
        DEPT_MANAGER = "DEPT_MANAGER", "部门经理"
        MANAGEMENT = "MANAGEMENT", "管理层"
        MULTI = "MULTI", "多岗"
        UNRESOLVED = "UNRESOLVED", "分类待确认"

    batch = models.ForeignKey(LaborAllocationBatch, on_delete=models.PROTECT, related_name="sources")
    employee_month_cost = models.ForeignKey("hr.EmployeeMonthCost", on_delete=models.PROTECT, related_name="+")
    personnel_group_code = models.CharField(max_length=32, choices=Group.choices)
    total_live_seconds = models.PositiveIntegerField(null=True, blank=True)
    eligible_project_count = models.PositiveIntegerField(null=True, blank=True)
    classification_snapshot = models.JSONField()
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "pm_labor_allocation_source"
        constraints = [
            models.UniqueConstraint(fields=["batch", "employee_month_cost"], name="pm_labor_source_cost"),
            models.CheckConstraint(condition=~Q(key_version=""), name="pm_labor_source_key"),
        ]

    def read_amounts(self):
        """读取项目分摊服务所需的该来源合计。"""
        payload = open_payroll_payload(self.amount_ciphertext, self.key_version, purpose="pm-labor-source",
                                       identity=[self.batch_id, self.employee_month_cost_id])
        return {key: d(value) for key, value in payload.items()}


class LaborAllocation(ProjectRecord):
    """一个成本来源按明确依据分给项目、部门或未分配项的一行。"""

    class Destination(models.TextChoices):
        PROJECT = "PROJECT", "项目"
        DEPARTMENT = "DEPARTMENT", "部门"
        UNALLOCATED = "UNALLOCATED", "未分配"

    class Method(models.TextChoices):
        FULL = "FULL", "全额"
        LIVE_TIME = "LIVE_TIME", "确认上播时长"
        PROJECT_COUNT = "PROJECT_COUNT", "确认项目数"
        DEPT_PROJECT_COUNT = "DEPT_PROJECT_COUNT", "确认部门项目数"
        COMPANY_PROJECT_COUNT = "COMPANY_PROJECT_COUNT", "确认公司项目数"
        MANUAL = "MANUAL", "人工确认"
        UNRESOLVED = "UNRESOLVED", "待确认"

    source = models.ForeignKey(LaborAllocationSource, db_column="allocation_source_id", on_delete=models.PROTECT, related_name="allocations")
    line_no = models.PositiveIntegerField()
    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    destination_code = models.CharField(max_length=32, choices=Destination.choices)
    method_code = models.CharField(max_length=32, choices=Method.choices)
    numerator = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    denominator = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    allocation_ratio = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    basis_snapshot = models.JSONField()
    amount_ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "pm_labor_allocation"
        indexes = [models.Index(fields=["project", "source"], name="pm_labor_project_source")]
        constraints = [
            models.UniqueConstraint(fields=["source", "line_no"], name="pm_labor_source_line"),
            models.CheckConstraint(condition=Q(line_no__gt=0) & ~Q(key_version=""), name="pm_labor_line_key"),
            models.CheckConstraint(
                condition=Q(destination_code="PROJECT", project__isnull=False, department__isnull=True)
                | Q(destination_code="DEPARTMENT", project__isnull=True, department__isnull=False, member__isnull=True)
                | Q(destination_code="UNALLOCATED", project__isnull=True, department__isnull=True, member__isnull=True),
                name="pm_labor_line_destination",
            ),
        ]

    def read_amounts(self):
        """读取金额和确认尾差调整，部门月结只采用最终落分金额。"""
        payload = open_payroll_payload(self.amount_ciphertext, self.key_version, purpose="pm-labor-line",
                                       identity=[self.source_id, self.line_no])
        return {key: d(value) for key, value in payload.items()}

    @property
    def allocated_amount(self):
        return self.read_amounts()["allocated_amount"]
