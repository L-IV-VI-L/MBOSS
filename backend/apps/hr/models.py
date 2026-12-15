"""员工档案及绩效方案的首批业务表。"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.infra.model_base import TimestampedModel


class RecordStatus(models.TextChoices):
    DRAFT = "DRAFT", "草稿"
    INCOMPLETE = "INCOMPLETE", "待补齐"
    CONFIRMED = "CONFIRMED", "已确认"
    VOID = "VOID", "作废"


class HrRecord(TimestampedModel):
    """记录写入账号，导入及自动操作允许账号为空。"""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        abstract = True


class ReviewableRecord(HrRecord):
    """保存业务记录的确认状态及确认人。"""

    status_code = models.CharField(
        max_length=32, choices=RecordStatus, default=RecordStatus.DRAFT
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.TextField(null=True, blank=True)
    remark = models.TextField(null=True, blank=True)

    class Meta:
        abstract = True


def confirmation_time_constraint(name):
    """约束已确认记录必须保存确认时间。"""

    return models.CheckConstraint(
        condition=Q(status_code__in=RecordStatus.values)
        & (~Q(status_code=RecordStatus.CONFIRMED) | Q(confirmed_at__isnull=False)),
        name=name,
    )


class EmployeeManager(models.Manager):
    def get_queryset(self):
        # 业务选人排除误建身份，原工号与审计仍可从历史任用追溯。
        return super().get_queryset().exclude(record_state_code=Employee.State.WITHDRAWN)


class Employee(HrRecord):
    """一次建档对应一名员工，历次任用共享稳定 ID。"""

    class State(models.TextChoices):
        ACTIVE = "ACTIVE", "可用"
        ARCHIVED = "ARCHIVED", "已归档"
        WITHDRAWN = "WITHDRAWN", "误建已撤销"

    objects = EmployeeManager()

    # SELF 权限来自显式的一对一绑定，未绑定的员工不会匹配任何登录账号。
    account = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    full_name = models.CharField(max_length=64)
    record_state_code = models.CharField(
        max_length=32, choices=State, default=State.ACTIVE
    )
    archive_reason = models.TextField(null=True, blank=True)
    # 业务服务校验任用归属，最近任用指针用于展示。
    latest_employment = models.ForeignKey(
        "hr.Employment",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "hr_employee"
        indexes = [models.Index(fields=["full_name"], name="hr_employee_name_idx")]


class EmployeePrivate(HrRecord):
    """以独立数据表承载受控证件载荷。"""

    employee = models.OneToOneField(
        Employee, on_delete=models.PROTECT, related_name="private_record"
    )
    identity_type_code = models.CharField(max_length=32, null=True, blank=True)
    identity_ciphertext = models.BinaryField(max_length=512, null=True, blank=True)
    identity_lookup_digest = models.CharField(
        max_length=64, null=True, blank=True, unique=True
    )
    encryption_key_version = models.CharField(max_length=32, null=True, blank=True)
    contact_ciphertext = models.BinaryField(null=True, blank=True, editable=False)
    contact_key_version = models.CharField(max_length=32, null=True, blank=True, editable=False)

    class Meta:
        db_table = "hr_employee_private"
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    identity_ciphertext__isnull=True,
                    identity_lookup_digest__isnull=True,
                    encryption_key_version__isnull=True,
                )
                | (
                    Q(
                        identity_ciphertext__isnull=False,
                        identity_lookup_digest__isnull=False,
                        encryption_key_version__isnull=False,
                    )
                    & ~Q(identity_lookup_digest="")
                    & ~Q(encryption_key_version="")
                ),
                name="hr_private_identity_group",
            ),
            models.CheckConstraint(
                condition=Q(contact_ciphertext__isnull=True, contact_key_version__isnull=True)
                | (Q(contact_ciphertext__isnull=False, contact_key_version__isnull=False) & ~Q(contact_key_version="")),
                name="hr_private_contact_group",
            ),
        ]


class EmployeeDemographicRevision(HrRecord):
    """HR 核验资料的加密快照。更正留作新版本，材料索引和人口资料不进入业务日志。"""
    private = models.ForeignKey(EmployeePrivate, on_delete=models.PROTECT, related_name="demographic_revisions")
    revision_no = models.PositiveIntegerField()
    ciphertext = models.BinaryField(editable=False)
    key_version = models.CharField(max_length=32, editable=False)

    class Meta:
        db_table = "hr_employee_demographic_revision"
        constraints = [models.UniqueConstraint(fields=["private", "revision_no"], name="hr_demo_revision_unique")]


class Employment(ReviewableRecord):
    """员工一次入职至离职的任用周期，工号在全历史唯一。"""

    employee = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="employments"
    )
    episode_no = models.PositiveIntegerField()
    employee_no = models.CharField(max_length=128, unique=True)
    hired_on = models.DateField()
    left_on = models.DateField(null=True, blank=True)
    probation_months = models.PositiveIntegerField(null=True, blank=True)
    probation_ends_on = models.DateField(null=True, blank=True)
    regularized_on = models.DateField(null=True, blank=True)
    leave_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_employment"
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "episode_no"], name="hr_employment_episode_uniq"
            ),
            models.CheckConstraint(
                condition=Q(episode_no__gt=0) & ~Q(employee_no=""),
                name="hr_employment_positive_no",
            ),
            models.CheckConstraint(
                condition=Q(left_on__isnull=True) | Q(left_on__gte=F("hired_on")),
                name="hr_employment_dates",
            ),
            confirmation_time_constraint("hr_employment_conf_time"),
        ]
        indexes = [
            models.Index(fields=["employee", "hired_on"], name="hr_employment_hired_idx")
        ]


class EmployeeNumberChange(HrRecord):
    """每次改号保留原号和经办人，任用、合同及工资外键保持不变。"""

    employment = models.ForeignKey(Employment, on_delete=models.PROTECT, related_name="number_changes")
    previous_no = models.CharField(max_length=128, unique=True)
    new_no = models.CharField(max_length=128)

    class Meta:
        db_table = "hr_employee_number_change"


class Position(HrRecord):
    """部门维护的岗位主档，保留旧版岗位流水供历史核查。"""

    department = models.ForeignKey(
        "org.Department", on_delete=models.PROTECT, related_name="hr_positions"
    )
    code = models.SlugField(max_length=32)
    name = models.CharField(max_length=64)
    is_active = models.BooleanField(default=True)
    default_grade_level = models.IntegerField(null=True, blank=True)
    last_employee_sequence = models.PositiveBigIntegerField(default=0)

    class Meta:
        db_table = "hr_position"
        constraints = [
            models.UniqueConstraint(
                fields=["department", "code"], name="hr_position_dept_code_uniq"
            )
        ]


class Assignment(ReviewableRecord):
    """某次任用的部门、岗位和用工分类历史。"""

    class EmploymentType(models.TextChoices):
        REGULAR = "REGULAR", "正式"
        PROBATION = "PROBATION", "试用"
        INTERN = "INTERN", "实习"
        PART_TIME = "PART_TIME", "兼职"

    class ChangeType(models.TextChoices):
        HIRE = "HIRE", "入职"
        TRANSFER = "TRANSFER", "调动"
        PROMOTE = "PROMOTE", "晋升"
        REGULARIZE = "REGULARIZE", "转正"
        CORRECTION = "CORRECTION", "更正"

    employment = models.ForeignKey(
        Employment, on_delete=models.PROTECT, related_name="assignments"
    )
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    department = models.ForeignKey(
        "org.Department",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    department_name_snapshot = models.CharField(max_length=64, null=True, blank=True)
    # 历史导入可只有岗位名称，已选岗位的任职仍独立保留当时名称。
    position = models.ForeignKey(
        Position, on_delete=models.PROTECT, related_name="assignments", null=True, blank=True
    )
    position_name = models.CharField(max_length=64, null=True, blank=True)
    job_title = models.CharField(max_length=64, null=True, blank=True)
    grade_code = models.CharField(max_length=32, null=True, blank=True)
    position_grade_level = models.IntegerField(null=True, blank=True)
    employment_type_code = models.CharField(max_length=32, choices=EmploymentType)
    manager_employee = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    change_type_code = models.CharField(max_length=32, choices=ChangeType)
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_assignment"
        constraints = [
            models.UniqueConstraint(
                fields=["employment", "valid_from"], name="hr_assignment_start_uniq"
            ),
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_to__gt=F("valid_from")),
                name="hr_assignment_dates",
            ),
            confirmation_time_constraint("hr_assignment_conf_time"),
        ]
        indexes = [
            models.Index(
                fields=["department", "valid_from"], name="hr_assignment_dept_idx"
            ),
            models.Index(
                fields=["position_grade_level", "valid_from"],
                name="hr_assignment_grade_idx",
            ),
            models.Index(
                fields=["employment_type_code", "valid_from"],
                name="hr_assignment_type_idx",
            ),
        ]


class PerformancePlan(HrRecord):
    """可由多个绩效适用关系独立引用的方案主档。"""

    class Category(models.TextChoices):
        PROJECT = "PROJECT", "项目绩效"
        RECRUITMENT = "RECRUITMENT", "招聘绩效"
        FINANCE_REWARD = "FINANCE_REWARD", "财务奖励"
        FIXED = "FIXED", "固定绩效"
        MANUAL = "MANUAL", "手工"

    plan_code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=128)
    plan_category_code = models.CharField(max_length=32, choices=Category)
    is_active = models.BooleanField(default=True)
    description = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_performance_plan"
        indexes = [
            models.Index(
                fields=["plan_category_code", "is_active"], name="hr_plan_category_idx"
            )
        ]


class PerformancePlanVersion(ReviewableRecord):
    """保存一次方案版本的输入定义、参数和核算配置。"""

    class CalculationKind(models.TextChoices):
        CONFIGURED = "CONFIGURED", "配置化"
        MANUAL = "MANUAL", "手工"

    plan = models.ForeignKey(
        PerformancePlan, on_delete=models.PROTECT, related_name="versions"
    )
    version_no = models.PositiveIntegerField()
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    calculation_kind_code = models.CharField(
        max_length=32, choices=CalculationKind, default=CalculationKind.CONFIGURED
    )
    schema_version = models.CharField(max_length=32, default="HR_RULE_V1")
    input_schema = models.JSONField()
    parameter_values = models.JSONField()
    engine_version = models.CharField(max_length=64)
    rounding_policy_code = models.CharField(max_length=32, null=True, blank=True)
    role_merge_policy = models.JSONField(null=True, blank=True)
    business_rule_text = models.TextField(null=True, blank=True)
    configuration_digest = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "hr_performance_plan_version"
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "version_no"], name="hr_plan_version_no_uniq"
            ),
            models.CheckConstraint(
                condition=Q(version_no__gt=0)
                & (Q(valid_to__isnull=True) | Q(valid_to__gt=F("valid_from"))),
                name="hr_plan_version_interval",
            ),
            confirmation_time_constraint("hr_plan_version_conf_time"),
        ]


class PerformancePlanComponent(HrRecord):
    """方案版本中按顺序执行的一项计算。"""

    class MatchPolicy(models.TextChoices):
        FIRST_MATCH = "FIRST_MATCH", "首条匹配"
        EXACTLY_ONE = "EXACTLY_ONE", "恰好一条"
        ALL_MATCH = "ALL_MATCH", "全部匹配"

    class NoMatchPolicy(models.TextChoices):
        INCOMPLETE = "INCOMPLETE", "待补齐"
        ERROR = "ERROR", "报错"
        ZERO = "ZERO", "显式为零"

    class Aggregation(models.TextChoices):
        SELECT_ONE = "SELECT_ONE", "选择一项"
        SUM = "SUM", "求和"

    class OutputKind(models.TextChoices):
        MONEY = "MONEY", "金额"
        DECIMAL = "DECIMAL", "十进制值"
        COUNT = "COUNT", "数量"
        RATIO = "RATIO", "比率"

    class Contribution(models.TextChoices):
        ADD = "ADD", "增加"
        DEDUCT = "DEDUCT", "扣减"
        INFORMATION = "INFORMATION", "仅供参考"

    class NegativeResultPolicy(models.TextChoices):
        ALLOW = "ALLOW", "允许负值"
        INCOMPLETE = "INCOMPLETE", "待补齐"
        ERROR = "ERROR", "报错"

    plan_version = models.ForeignKey(
        PerformancePlanVersion, on_delete=models.PROTECT, related_name="components"
    )
    component_code = models.CharField(max_length=48)
    name = models.CharField(max_length=128)
    evaluation_order = models.PositiveIntegerField()
    match_policy_code = models.CharField(max_length=32, choices=MatchPolicy)
    no_match_policy_code = models.CharField(
        max_length=32, choices=NoMatchPolicy, default=NoMatchPolicy.INCOMPLETE
    )
    aggregation_code = models.CharField(max_length=32, choices=Aggregation)
    output_kind_code = models.CharField(
        max_length=32, choices=OutputKind, default=OutputKind.MONEY
    )
    unit_code = models.CharField(max_length=32)
    contribution_code = models.CharField(max_length=32, choices=Contribution)
    rounding_policy_code = models.CharField(max_length=32, null=True, blank=True)
    negative_result_policy_code = models.CharField(
        max_length=32,
        choices=NegativeResultPolicy,
        default=NegativeResultPolicy.INCOMPLETE,
    )
    is_enabled = models.BooleanField(default=True)

    class Meta:
        db_table = "hr_performance_plan_component"
        constraints = [
            models.UniqueConstraint(
                fields=["plan_version", "component_code"], name="hr_component_code_uniq"
            ),
            models.UniqueConstraint(
                fields=["plan_version", "evaluation_order"], name="hr_component_order_uniq"
            ),
            models.CheckConstraint(
                condition=Q(match_policy_code="ALL_MATCH", aggregation_code="SUM")
                | Q(
                    match_policy_code__in=["FIRST_MATCH", "EXACTLY_ONE"],
                    aggregation_code="SELECT_ONE",
                ),
                name="hr_component_match_aggregation",
            ),
            models.CheckConstraint(
                condition=(Q(output_kind_code="MONEY") | Q(contribution_code="INFORMATION"))
                & ~Q(contribution_code="DEDUCT", negative_result_policy_code="ALLOW"),
                name="hr_component_contribution",
            ),
        ]


class PerformancePlanRule(HrRecord):
    """计算项下的条件分支及结构化算式。"""

    plan_version = models.ForeignKey(
        PerformancePlanVersion, on_delete=models.PROTECT, related_name="rules"
    )
    # 服务在保存及发布时校验计算项所属版本与 plan_version 一致。
    component = models.ForeignKey(
        PerformancePlanComponent, on_delete=models.PROTECT, related_name="rules"
    )
    line_no = models.PositiveIntegerField()
    rule_code = models.CharField(max_length=48)
    priority = models.PositiveIntegerField()
    is_enabled = models.BooleanField(default=True)
    condition_expression = models.JSONField()
    calculation_expression = models.JSONField()
    condition_note = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_performance_plan_rule"
        constraints = [
            models.UniqueConstraint(
                fields=["plan_version", "line_no"], name="hr_plan_rule_line_uniq"
            ),
            models.UniqueConstraint(
                fields=["plan_version", "rule_code"], name="hr_plan_rule_code_uniq"
            ),
            models.UniqueConstraint(
                fields=["component", "priority"], name="hr_plan_rule_priority_uniq"
            ),
            models.CheckConstraint(
                condition=Q(line_no__gt=0) & ~Q(rule_code=""), name="hr_plan_rule_identity"
            ),
        ]


class MemberPlan(ReviewableRecord):
    """直播间或管理范围内一个业务角色的方案绑定修订。"""

    class Scope(models.TextChoices):
        ROOM = "ROOM", "直播间"
        PROJECT = "PROJECT", "品牌项目"
        MANAGED_PROJECTS = "MANAGED_PROJECTS", "所管项目"

    scope_code = models.CharField(max_length=32, choices=Scope)
    project_room = models.ForeignKey(
        "pm.ProjectRoom", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    project = models.ForeignKey(
        "pm.Project", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    manager_employee = models.ForeignKey(
        "hr.Employee", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    role_code = models.CharField(max_length=32)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="revisions", null=True, blank=True
    )
    plan = models.ForeignKey(
        PerformancePlan, on_delete=models.PROTECT, related_name="member_plans"
    )
    # 确认时记录试算采用的版本，以及输入、预期值和实际结果的快照。
    plan_version = models.ForeignKey(
        PerformancePlanVersion,
        on_delete=models.PROTECT,
        related_name="member_plans",
        null=True,
        blank=True,
    )
    trial_snapshot = models.JSONField(null=True, blank=True)
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "hr_member_plan"
        constraints = [
            models.UniqueConstraint(
                fields=["project_room", "role_code", "valid_from", "revision_no"],
                name="hr_member_plan_room_uniq",
            ),
            models.UniqueConstraint(
                fields=["project", "role_code", "valid_from", "revision_no"],
                name="hr_member_plan_project_uniq",
            ),
            models.UniqueConstraint(
                fields=["manager_employee", "role_code", "valid_from", "revision_no"],
                name="hr_member_plan_manager_uniq",
            ),
            models.CheckConstraint(
                condition=Q(
                    scope_code="ROOM",
                    project_room__isnull=False,
                    project__isnull=True,
                    manager_employee__isnull=True,
                )
                | Q(
                    scope_code="PROJECT",
                    project_room__isnull=True,
                    project__isnull=False,
                    manager_employee__isnull=True,
                )
                | Q(
                    scope_code="MANAGED_PROJECTS",
                    project_room__isnull=True,
                    project__isnull=True,
                    manager_employee__isnull=False,
                ),
                name="hr_member_plan_scope_anchor",
            ),
            models.CheckConstraint(
                condition=Q(revision_no__gt=0)
                & (Q(valid_to__isnull=True) | Q(valid_to__gt=F("valid_from")))
                & ~Q(role_code=""),
                name="hr_member_plan_interval",
            ),
            models.CheckConstraint(
                condition=~Q(status_code=RecordStatus.CONFIRMED)
                | Q(plan_version__isnull=False, trial_snapshot__isnull=False),
                name="hr_member_plan_trial_evidence",
            ),
            confirmation_time_constraint("hr_member_plan_conf_time"),
        ]
        indexes = [
            models.Index(fields=["plan", "valid_from"], name="hr_member_plan_valid_idx")
        ]


from apps.hr.commission_run_models import CommissionRun, CommissionShare  # noqa: E402,F401
from apps.hr.attendance_models import AttendanceEvidence, AttendanceMonth  # noqa: E402,F401
from apps.hr.performance_input_models import PerformanceInput, PerformanceInputSource  # noqa: E402,F401
from apps.hr.special_event_models import SpecialEvent, SpecialRewardTemplate  # noqa: E402,F401
from apps.hr.payroll_input_models import SocialInput, SocialInputItem, WageStandard, WageStandardItem  # noqa: E402,F401
from apps.hr.payroll_models import PaymentFeedback, PayrollAdjustment, PayrollBatch, PayrollLine, PayrollRecord, TaxInput  # noqa: E402,F401
from apps.hr.performance_result_models import PerformanceItem, PerformanceItemComponent, PerformanceItemSource  # noqa: E402,F401
from apps.hr.employee_cost_models import EmployeeMonthCost, EmployeeMonthCostLine  # noqa: E402,F401
from apps.hr.roster_import_models import RosterImportSource  # noqa: E402,F401

class CommissionScheme(HrRecord):
    """HR 独立建档，主档和规则在同一事务保存，不要求先有项目或成员。"""

    plan = models.OneToOneField(PerformancePlan, on_delete=models.PROTECT)
    basis = models.CharField(max_length=24)
    rule = models.JSONField()
    manual_adjustment = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)


class ProjectSchemeOption(HrRecord):
    """项目可选方案，同一方案可被多个项目引用。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    scheme = models.ForeignKey(CommissionScheme, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "scheme"], name="hr_project_scheme_option")]


class PersonalSchemeChoice(HrRecord):
    """每项目每人仅有一个当前选择，同一人在多个岗位仍只保存一次。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    option = models.ForeignKey(ProjectSchemeOption, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "employee"], name="hr_project_person_choice")]


class ProjectCommissionRule(HrRecord):
    """保存项目角色的自定义草稿，发布后固定生效月份与可执行版本。"""

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT)
    role_code = models.CharField(max_length=32)
    name = models.CharField(max_length=128)
    effective_month = models.DateField()
    configuration = models.JSONField()
    sample_inputs = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    plan_version = models.OneToOneField(PerformancePlanVersion, null=True, on_delete=models.PROTECT)
    # 草稿可同月并存。发布时以非空月份建立跨数据库可执行的唯一约束。
    published_month = models.DateField(null=True)
    archived_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "hr_project_commission_rule"
        constraints = [
            models.UniqueConstraint(fields=["project", "role_code", "published_month"], name="hr_role_pub_month_uniq"),
            models.CheckConstraint(
                condition=(Q(published_month__isnull=True, plan_version__isnull=True)
                           | Q(published_month__isnull=False, published_month=F("effective_month"), plan_version__isnull=False)),
                name="hr_role_pub_state",
            ),
        ]
