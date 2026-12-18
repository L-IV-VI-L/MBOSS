"""项目管理的基础资料、历史归属与首批经营事实模型。"""

import uuid

from django.conf import settings
from django.db import models
from .external_rank_models import ExternalHostRank

from apps.infra.model_base import TimestampedModel


class ConfirmationStatus(models.TextChoices):
    """待业务确认的版本状态。"""

    DRAFT = "DRAFT", "草稿"
    INCOMPLETE = "INCOMPLETE", "待补齐"
    CONFIRMED = "CONFIRMED", "已确认"
    VOID = "VOID", "已作废"


class HealthCode(models.TextChoices):
    """品牌项目的经营健康标识。"""

    GREEN = "GREEN", "绿灯"
    YELLOW = "YELLOW", "黄灯"
    RED = "RED", "红灯"


class ProjectRecord(TimestampedModel):
    """保留操作人及时间，历史记录使用稳定账号引用。"""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    remark = models.TextField(null=True, blank=True)

    class Meta:
        abstract = True


class ConfirmableRecord(ProjectRecord):
    """确认时刻由业务服务填写，导入记录可以使用来源代替人工确认账号。"""

    status_code = models.CharField(
        max_length=32, choices=ConfirmationStatus.choices, default=ConfirmationStatus.DRAFT,
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.TextField(null=True, blank=True)

    class Meta:
        abstract = True


def confirmation_time_constraint(name):
    """已确认状态必须具有可追溯的确认时刻。"""
    return models.CheckConstraint(
        condition=~models.Q(status_code=ConfirmationStatus.CONFIRMED) | models.Q(confirmed_at__isnull=False),
        name=name,
    )


class Client(ProjectRecord):
    """代运营客户档案，编号与建档请求身份在事务提交后保持稳定。"""

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "启用"
        INACTIVE = "INACTIVE", "停用"

    client_code = models.CharField(max_length=32, unique=True)
    code_month = models.DateField()
    sequence_no = models.BigIntegerField()
    create_request_key = models.CharField(max_length=64, unique=True)
    create_request_fingerprint = models.CharField(max_length=64)
    name = models.CharField(max_length=128)
    short_name = models.CharField(max_length=64, null=True, blank=True)
    status_code = models.CharField(max_length=32, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        db_table = "pm_client"
        indexes = [models.Index(fields=["name"], name="pm_client_name")]
        constraints = [
            models.UniqueConstraint(fields=["code_month", "sequence_no"], name="pm_client_month_seq"),
            models.CheckConstraint(condition=models.Q(code_month__day=1), name="pm_client_month_start"),
            models.CheckConstraint(condition=models.Q(sequence_no__gt=0), name="pm_client_positive_seq"),
            models.CheckConstraint(
                condition=models.Q(status_code__in=("ACTIVE", "INACTIVE")), name="pm_client_status",
            ),
        ]

    def __str__(self):
        return self.name


class CodeSequence(TimestampedModel):
    """每种编号及月份的最后已用流水，由建档服务在事务中锁定递增。"""

    class Kind(models.TextChoices):
        """客户和品牌项目分别取号。"""

        CLIENT = "CLIENT", "客户"
        PROJECT = "PROJECT", "项目"

    code_kind = models.CharField(max_length=16, choices=Kind.choices)
    period_month = models.DateField()
    last_value = models.BigIntegerField(default=0)
    rule_version = models.CharField(max_length=32, default="MONTHLY_V1")
    remark = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_code_sequence"
        constraints = [
            models.UniqueConstraint(fields=["code_kind", "period_month"], name="pm_seq_kind_month"),
            models.CheckConstraint(condition=models.Q(code_kind__in=("CLIENT", "PROJECT")), name="pm_seq_kind"),
            models.CheckConstraint(condition=models.Q(period_month__day=1), name="pm_seq_month_start"),
            models.CheckConstraint(condition=models.Q(last_value__gte=0), name="pm_seq_nonnegative"),
        ]


class LiveRoom(ProjectRecord):
    """独立管理可排班的直播间及其外部平台标识。"""

    room_code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=64)
    platform_code = models.CharField(max_length=32, null=True, blank=True)
    external_room_key = models.CharField(max_length=128, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "pm_live_room"
        indexes = [models.Index(fields=["platform_code", "external_room_key"], name="pm_room_platform_key")]

    def __str__(self):
        return self.name


class Project(ProjectRecord):
    """品牌代运营项目主档，当前归属和对应历史版本由业务事务维护。"""

    class Status(models.TextChoices):
        """品牌项目当前业务状态。"""

        ONGOING = "ONGOING", "存续"
        ENDED = "ENDED", "结束"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="projects")
    project_code = models.CharField(max_length=32, unique=True)
    code_month = models.DateField()
    sequence_no = models.BigIntegerField()
    create_request_key = models.CharField(max_length=64, unique=True)
    create_request_fingerprint = models.CharField(max_length=64)
    name = models.CharField(max_length=128)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    status_code = models.CharField(max_length=32, choices=Status.choices, default=Status.ONGOING)
    health_code = models.CharField(max_length=32, choices=HealthCode.choices, null=True, blank=True)
    grade_code = models.CharField(max_length=32, null=True, blank=True)
    business_type_code = models.CharField(max_length=32, null=True, blank=True)
    assessment_note = models.TextField(null=True, blank=True)
    current_revision_no = models.IntegerField(default=1)

    class Meta:
        db_table = "pm_project"
        indexes = [
            models.Index(fields=["client", "status_code"], name="pm_project_client_status"),
            models.Index(fields=["department", "status_code"], name="pm_project_dept_status"),
            models.Index(fields=["name"], name="pm_project_name"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["code_month", "sequence_no"], name="pm_project_month_seq"),
            models.CheckConstraint(condition=models.Q(code_month__day=1), name="pm_project_month_start"),
            models.CheckConstraint(condition=models.Q(sequence_no__gt=0), name="pm_project_positive_seq"),
            models.CheckConstraint(condition=models.Q(current_revision_no__gt=0), name="pm_project_positive_rev"),
            models.CheckConstraint(
                condition=models.Q(ends_on__isnull=True) | models.Q(ends_on__gte=models.F("starts_on")),
                name="pm_project_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(status_code__in=("ONGOING", "ENDED")),
                name="pm_project_status",
            ),
        ]

    def __str__(self):
        return self.name


class CurrentTimeline(models.Manager):
    """按业务时刻匹配的版本。已确认原单仍可用主键读取它采用的原始快照。"""

    def get_queryset(self):
        return super().get_queryset().filter(superseded_for_attribution=False)


class ProjectVersion(ProjectRecord):
    """按业务生效时刻保存项目属性与部门归属快照。"""

    objects = models.Manager()
    timeline = CurrentTimeline()
    superseded_for_attribution = models.BooleanField(default=False)

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="versions")
    revision_no = models.IntegerField()
    effective_from_at = models.DateTimeField()
    effective_to_at = models.DateTimeField(null=True, blank=True)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="+")
    department_name_snapshot = models.CharField(max_length=64)
    project_name_snapshot = models.CharField(max_length=128)
    project_status_code = models.CharField(max_length=32, choices=Project.Status.choices)
    health_code = models.CharField(max_length=32, choices=HealthCode.choices, null=True, blank=True)
    grade_code = models.CharField(max_length=32, null=True, blank=True)
    assessment_note = models.TextField(null=True, blank=True)
    change_reason = models.TextField(null=True, blank=True)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "pm_project_version"
        indexes = [
            models.Index(fields=["project", "effective_from_at"], name="pm_pver_project_from"),
            models.Index(fields=["department", "effective_from_at"], name="pm_pver_dept_from"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["project", "revision_no"], name="pm_pver_project_rev"),
            models.CheckConstraint(condition=models.Q(revision_no__gt=0), name="pm_pver_positive_rev"),
            models.CheckConstraint(
                condition=(
                    models.Q(effective_to_at__isnull=True)
                    | models.Q(effective_to_at__gt=models.F("effective_from_at"))
                ),
                name="pm_pver_effective_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(project_status_code__in=Project.Status.values),
                name="pm_pver_project_status",
            ),
        ]


class ProjectHealthRequest(TimestampedModel):
    """保存负责人提报的灯色以及另一位项目部门经理的复核结果。"""

    class Status(models.TextChoices):
        PENDING = "PENDING", "待复核"
        APPROVED = "APPROVED", "已通过"
        REJECTED = "REJECTED", "已驳回"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="health_requests")
    source_version = models.ForeignKey(ProjectVersion, on_delete=models.PROTECT, related_name="+")
    applied_version = models.OneToOneField(ProjectVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    proposed_code = models.CharField(max_length=32, choices=HealthCode.choices)
    reason = models.TextField()
    status_code = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    request_key = models.CharField(max_length=64, unique=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    submit_member = models.ForeignKey("ProjectMember", on_delete=models.PROTECT, related_name="+")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    review_member = models.ForeignKey("ProjectMember", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")

    class Meta:
        db_table = "pm_project_health_request"
        indexes = [models.Index(fields=["project", "status_code", "id"], name="pm_health_project_state")]
        constraints = [
            models.CheckConstraint(condition=models.Q(proposed_code__in=HealthCode.values), name="pm_health_light_valid"),
            models.CheckConstraint(condition=(
                models.Q(status_code="PENDING", reviewed_at__isnull=True, reviewed_by__isnull=True, review_member__isnull=True, applied_version__isnull=True)
                | models.Q(status_code="APPROVED", reviewed_at__isnull=False, reviewed_by__isnull=False, review_member__isnull=False, applied_version__isnull=False)
                | models.Q(status_code="REJECTED", reviewed_at__isnull=False, reviewed_by__isnull=False, review_member__isnull=False, applied_version__isnull=True)
            ), name="pm_health_review_outcome"),
        ]


class ProjectSalesExpense(TimestampedModel):
    """部门经理对项目月费用的独立填报。首版项目归属和历次填报人均可追溯。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="sales_reports")
    project_version = models.ForeignKey(ProjectVersion, on_delete=models.PROTECT, related_name="+")
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField()
    sales_expense = models.DecimalField(max_digits=18, decimal_places=2)
    source_reference = models.CharField(max_length=255)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    request_key = models.CharField(max_length=64, unique=True)

    class Meta:
        db_table = "pm_project_sales_expense"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_sales_month_revision"),
            models.CheckConstraint(condition=models.Q(period_month__day=1, revision_no__gt=0, sales_expense__gte=0),
                                   name="pm_sales_valid_report"),
        ]


class ProjectPenaltyReport(TimestampedModel):
    """部门经理对项目月扣罚的独立填报。首版项目归属和历次填报人均可追溯。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="penalty_reports")
    project_version = models.ForeignKey(ProjectVersion, on_delete=models.PROTECT, related_name="+")
    period_month = models.DateField()
    revision_no = models.PositiveIntegerField()
    project_penalty = models.DecimalField(max_digits=18, decimal_places=2)
    source_reference = models.CharField(max_length=255)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    baseline = models.CharField(max_length=32)
    request_key = models.CharField(max_length=64, unique=True)

    class Meta:
        db_table = "pm_project_penalty_report"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_penalty_month_revision"),
            models.CheckConstraint(condition=models.Q(period_month__day=1, revision_no__gt=0, project_penalty__gte=0),
                                   name="pm_penalty_valid_report"),
        ]


class ProjectTerms(ConfirmableRecord):
    """按生效期维护品牌项目收费条款，保留未确认的佣金或结款信息。"""

    class CooperationMode(models.TextChoices):
        """客户合作方式。"""

        BASE_PLUS_COMMISSION = "BASE_PLUS_COMMISSION", "基础服务费加佣金"
        COMMISSION = "COMMISSION", "佣金"
        COMMISSION_WITH_AD_SPEND = "COMMISSION_WITH_AD_SPEND", "佣金含投放消耗"
        OTHER = "OTHER", "其他"
        UNRESOLVED = "UNRESOLVED", "待确认"

    class CommissionKind(models.TextChoices):
        """原始佣金约定的表达类型。"""

        RATE = "RATE", "比例"
        AMOUNT = "AMOUNT", "金额"
        TEXT = "TEXT", "原文"
        UNRESOLVED = "UNRESOLVED", "待确认"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="terms_versions")
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    revision_no = models.IntegerField()
    cooperation_mode_code = models.CharField(
        max_length=32, choices=CooperationMode.choices, default=CooperationMode.UNRESOLVED,
    )
    base_service_fee = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    settlement_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    commission_kind_code = models.CharField(
        max_length=32, choices=CommissionKind.choices, default=CommissionKind.UNRESOLVED,
    )
    commission_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    commission_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    commission_note = models.TextField(null=True, blank=True)
    invoice_tax_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    terms_reference = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_project_terms"
        constraints = [
            models.UniqueConstraint(fields=["project", "valid_from", "revision_no"], name="pm_terms_project_rev"),
            models.CheckConstraint(condition=models.Q(revision_no__gt=0), name="pm_terms_positive_rev"),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=models.F("valid_from")),
                name="pm_terms_valid_dates",
            ),
            confirmation_time_constraint("pm_terms_confirmed_time"),
        ]


class ProjectRoom(ConfirmableRecord):
    """品牌项目与一个直播间在左闭右开期间内的关联。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="room_links")
    room = models.ForeignKey(LiveRoom, on_delete=models.PROTECT, related_name="project_links")
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_project_room"
        indexes = [models.Index(fields=["room", "valid_from"], name="pm_project_room_from")]
        constraints = [
            models.UniqueConstraint(fields=["project", "room", "valid_from"], name="pm_proom_project_room_from"),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=models.F("valid_from")),
                name="pm_proom_valid_dates",
            ),
            confirmation_time_constraint("pm_proom_confirmed_time"),
        ]


class ProjectMember(ConfirmableRecord):
    """保存项目层管理或人员安排，以及具体直播间的业务角色。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="members")
    project_room = models.ForeignKey(
        ProjectRoom, on_delete=models.PROTECT, null=True, blank=True, related_name="members",
    )
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="+")
    role_code = models.CharField(max_length=32)
    role_name_snapshot = models.CharField(max_length=64)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    join_reason = models.TextField(null=True, blank=True)
    exit_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_project_member"
        indexes = [
            models.Index(fields=["employee", "valid_from"], name="pm_member_employee_from"),
            models.Index(fields=["project", "role_code", "project_room", "valid_from"], name="pm_member_scope_from"),
        ]
        constraints = [
            # MySQL 允许唯一键重复 NULL，项目层成员的防重由锁定品牌项目的服务事务完成。
            models.UniqueConstraint(
                fields=["project", "employee", "role_code", "project_room", "valid_from"],
                name="pm_member_role_scope",
            ),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=models.F("valid_from")),
                name="pm_member_valid_dates",
            ),
            confirmation_time_constraint("pm_member_confirmed_time"),
        ]


class MonthlyTarget(ConfirmableRecord):
    """保存项目月度目标的一个版本及手工填报值。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="monthly_targets")
    period_month = models.DateField()
    revision_no = models.IntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    submitted_on = models.DateField()
    target_gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    target_roi = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    target_settlement = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    original_budget_payload = models.JSONField()
    decomposition_rule_version = models.CharField(max_length=64, null=True, blank=True)
    change_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_monthly_target"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_target_project_month_rev"),
            models.CheckConstraint(condition=models.Q(period_month__day=1), name="pm_target_month_start"),
            models.CheckConstraint(condition=models.Q(revision_no__gt=0), name="pm_target_positive_rev"),
            confirmation_time_constraint("pm_target_confirmed_time"),
        ]


class LiveFactVersion(ConfirmableRecord):
    """每行固定一版实播事实，原确认状态留在历史行。"""

    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="successor",
    )
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        abstract = True


def live_fact_version_constraint(name):
    """原版无前版和更正原因，修订版须保留前版及更正依据。"""
    return models.CheckConstraint(
        condition=(
            models.Q(revision_no=1, supersedes__isnull=True, correction_reason__isnull=True)
            | (
                models.Q(revision_no__gt=1, supersedes__isnull=False, correction_reason__isnull=False)
                & ~models.Q(correction_reason="")
            )
        ),
        name=name,
    )


class LiveSession(LiveFactVersion):
    """按稳定场次标识保存实播时段及当时项目归属的版本。"""

    project_room = models.ForeignKey(ProjectRoom, on_delete=models.PROTECT, related_name="live_sessions")
    project_version = models.ForeignKey(ProjectVersion, on_delete=models.PROTECT, related_name="+")
    planned_shift = models.ForeignKey(
        "pm.Shift", on_delete=models.PROTECT, null=True, blank=True, related_name="live_sessions",
    )
    session_key = models.CharField(max_length=64)
    business_date = models.DateField(null=True, blank=True)
    actual_start_at = models.DateTimeField()
    actual_end_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    execution_note = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_live_session"
        indexes = [
            models.Index(fields=["project_room", "business_date", "actual_start_at"], name="pm_session_room_date_start"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["session_key", "revision_no"], name="pm_lsession_identity_rev"),
            live_fact_version_constraint("pm_lsession_revision_shape"),
            models.CheckConstraint(
                condition=models.Q(actual_end_at__isnull=True) | models.Q(actual_end_at__gt=models.F("actual_start_at")),
                name="pm_session_actual_times",
            ),
            models.CheckConstraint(
                condition=models.Q(duration_seconds__isnull=True) | models.Q(duration_seconds__gte=0),
                name="pm_session_duration",
            ),
            confirmation_time_constraint("pm_session_confirmed_time"),
        ]


class LiveParticipant(LiveFactVersion):
    """按稳定参与段身份保存员工、业务角色与实际时段的版本。"""

    participant_key = models.UUIDField(default=uuid.uuid4, editable=False)
    session = models.ForeignKey(LiveSession, on_delete=models.PROTECT, related_name="participants")
    employee = models.ForeignKey("hr.Employee", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey(ProjectMember, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    role_code = models.CharField(max_length=32)
    joined_at = models.DateTimeField()
    left_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.IntegerField(null=True, blank=True)
    performance_share = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    replacement_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_live_participant"
        indexes = [
            models.Index(fields=["employee", "joined_at"], name="pm_participant_emp_joined"),
            models.Index(fields=["session", "employee", "role_code", "joined_at"], name="pm_participant_fact_lookup"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["participant_key", "revision_no"], name="pm_lpart_identity_rev"),
            live_fact_version_constraint("pm_lpart_revision_shape"),
            models.CheckConstraint(
                condition=models.Q(left_at__isnull=True) | models.Q(left_at__gt=models.F("joined_at")),
                name="pm_participant_actual_times",
            ),
            models.CheckConstraint(
                condition=models.Q(duration_seconds__isnull=True) | models.Q(duration_seconds__gte=0),
                name="pm_participant_duration",
            ),
            confirmation_time_constraint("pm_participant_confirmed_time"),
        ]


class MonthlyMetric(ConfirmableRecord):
    """保存品牌项目一版月度经营结果及其输入清单。"""

    BRAND_STATEMENT = "BRAND_STATEMENT"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="monthly_metrics")
    project_version = models.ForeignKey(ProjectVersion, on_delete=models.PROTECT, related_name="+")
    period_month = models.DateField()
    revision_no = models.IntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64)
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey(
        "infra.PrivateFile", on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    total_gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    total_ad_spend = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    final_gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    implied_refund_rate = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    # 品牌先确认 GSV、实播尚未汇总时，时长未知。
    live_duration_seconds = models.IntegerField(null=True, blank=True)
    input_manifest_digest = models.CharField(max_length=64)
    input_manifest = models.JSONField()
    gsv_confirmation_note = models.TextField(null=True, blank=True)
    no_live_invalidated_at = models.DateTimeField(null=True, blank=True)
    live_fact_invalidated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "pm_monthly_metric"
        constraints = [
            models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_metric_project_month_rev"),
            models.CheckConstraint(condition=models.Q(period_month__day=1), name="pm_metric_month_start"),
            models.CheckConstraint(condition=models.Q(revision_no__gt=0), name="pm_metric_positive_rev"),
            models.CheckConstraint(condition=models.Q(live_duration_seconds__gte=0), name="pm_metric_live_duration"),
            confirmation_time_constraint("pm_metric_confirmed_time"),
        ]


class HostWorkTypeReview(ProjectRecord):
    """按参播当日任职及项目所属部门登记试用、实习主播的全职或兼职依据。"""
    assignment = models.ForeignKey("hr.Assignment", on_delete=models.PROTECT)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    revision_no = models.PositiveIntegerField()
    employment_group = models.CharField(max_length=16)
    evidence = models.CharField(max_length=255)

    class Meta:
        db_table = "pm_host_work_type_review"
        constraints = [
            models.UniqueConstraint(fields=("assignment", "department", "revision_no"), name="pm_host_work_type_version"),
            models.CheckConstraint(condition=models.Q(employment_group__in=("FULL_TIME", "PART_TIME")), name="pm_host_work_type_choice"),
        ]


class RoleMonthBasis(ProjectRecord):
    """项目经理确认的个人归属原单。按项目、角色、月份、依据类别及结算链追加版本。"""

    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)
    role_code = models.CharField(max_length=32)
    period_month = models.DateField()
    kind = models.CharField(max_length=16)
    origin_key = models.CharField(max_length=128, blank=True)
    settlement = models.ForeignKey("pm.SettlementFeedback", null=True, on_delete=models.PROTECT)
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="revision")
    revision_no = models.PositiveIntegerField()
    facts = models.JSONField()
    digest = models.CharField(max_length=64)
    evidence_note = models.CharField(max_length=500)

    class Meta:
        db_table = "pm_role_month_basis"
        constraints = [models.UniqueConstraint(fields=("project","role_code","period_month","kind","origin_key","revision_no"),
                                               name="pm_role_basis_version")]


# Django 从应用模型入口注册各业务专题的模型。
from apps.pm.metrics_models import (  # noqa: E402,F401
    MetricCapture, MetricCaptureValue, MetricDefinition, PerformanceAttribution, SessionMetric,
)
from apps.pm.schedule_models import (  # noqa: E402,F401
    ScheduleNotification, ScheduleRelease, ScheduleReleaseItem, Shift, ShiftChange, ShiftParticipant, ShiftRegistration, ShiftTemplate,
)
from apps.pm.violations_models import Violation, ViolationParty  # noqa: E402,F401
from apps.pm.finance_input_models import (  # noqa: E402,F401
    ExpenseAllocation, ExpenseInput, MonthlyFinanceInput, ProjectRevenueEstimate, SettlementFeedback,
)
from apps.pm.project_lifecycle_models import TargetBreakdown  # noqa: E402,F401
from apps.pm.allocation_models import LaborAllocation, LaborAllocationBatch, LaborAllocationSource  # noqa: E402,F401
from apps.pm.month_result_models import MonthResult, MonthResultSource  # noqa: E402,F401
from apps.pm.business_day_models import BusinessDayReview  # noqa: E402,F401
from apps.pm.transfer_models import ProjectDepartmentTransfer  # noqa: E402,F401
from apps.pm.self_gsv_models import PersonalGsvEntry, PersonalGsvImage  # noqa: E402,F401
from apps.pm.duty_models import DutyGsvDecision, DutyPoint, DutyReading, DutyReview, DutyTask  # noqa: E402,F401
from apps.pm.exception_models import ProjectException, ProjectExceptionEvent  # noqa: E402,F401
from apps.pm.client_delivery_models import ClientDelivery, ClientReceipt  # noqa: E402,F401
