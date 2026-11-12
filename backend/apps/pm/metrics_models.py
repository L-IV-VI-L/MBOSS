"""经营来源、实播经营结果及个人业绩归属。"""

from django.db import models
from django.db.models import F, Q

from .models import ConfirmableRecord, ProjectRecord, confirmation_time_constraint


class MetricDefinition(ProjectRecord):
    """一个经营指标的一版口径和数据类型。"""

    class Kind(models.TextChoices):
        DECIMAL = "DECIMAL", "十进制"
        INTEGER = "INTEGER", "整数"
        TEXT = "TEXT", "原文"

    class Aggregation(models.TextChoices):
        SUM = "SUM", "加总"
        WEIGHTED = "WEIGHTED", "加权"
        MAX = "MAX", "最大"
        LAST = "LAST", "末值"
        UNRESOLVED = "UNRESOLVED", "待确定"

    metric_code = models.CharField(max_length=48)
    name = models.CharField(max_length=64)
    unit_code = models.CharField(max_length=32)
    value_kind_code = models.CharField(max_length=32, choices=Kind.choices)
    aggregation_code = models.CharField(max_length=32, choices=Aggregation.choices)
    definition_text = models.TextField(null=True, blank=True)
    definition_version = models.CharField(max_length=32)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "pm_metric_definition"
        constraints = [models.UniqueConstraint(fields=["metric_code", "definition_version"], name="pm_metric_def_version")]


class MetricCapture(ConfirmableRecord):
    """保存原始读数的确认版本及可追溯的来源身份。"""

    class Scope(models.TextChoices):
        SESSION = "SESSION", "实播"
        ROOM_DAY = "ROOM_DAY", "直播间日"
        PROJECT_DAY = "PROJECT_DAY", "项目日"
        EXTERNAL_ACCOUNT = "EXTERNAL_ACCOUNT", "外部账号"
        PARTICIPANT = "PARTICIPANT", "实播参与段"

    class ReadingKind(models.TextChoices):
        CUMULATIVE = "CUMULATIVE", "累计"
        INTERVAL = "INTERVAL", "区间"
        SNAPSHOT = "SNAPSHOT", "时点"
        UNRESOLVED = "UNRESOLVED", "待确认"

    project = models.ForeignKey("pm.Project", on_delete=models.PROTECT, related_name="metric_captures")
    project_room = models.ForeignKey("pm.ProjectRoom", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    session = models.ForeignKey("pm.LiveSession", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    live_participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    capture_key = models.CharField(max_length=64)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_system_code = models.CharField(max_length=32)
    source_record_key = models.CharField(max_length=128)
    source_version_key = models.CharField(max_length=64)
    source_line_key = models.CharField(max_length=64, default="ROOT")
    source_reference = models.CharField(max_length=255, null=True, blank=True)
    source_file = models.ForeignKey("infra.PrivateFile", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    source_fingerprint = models.CharField(max_length=64)
    scope_code = models.CharField(max_length=32, choices=Scope.choices)
    business_date = models.DateField(null=True, blank=True)
    captured_at = models.DateTimeField()
    # 由来源提供的累计序列键，差量计算还须核对归属、口径、共同累计起点和区间端点。
    series_key = models.CharField(max_length=128, null=True, blank=True)
    coverage_start_at = models.DateTimeField(null=True, blank=True)
    coverage_end_at = models.DateTimeField(null=True, blank=True)
    reading_kind_code = models.CharField(max_length=32, choices=ReadingKind.choices)
    gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    ad_spend = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    parser_version = models.CharField(max_length=64, null=True, blank=True)
    raw_payload = models.JSONField(default=dict)
    parsed_payload = models.JSONField(null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_metric_capture"
        indexes = [
            models.Index(fields=["project", "business_date", "captured_at"], name="pm_cap_project_date"),
            models.Index(fields=["session", "captured_at"], name="pm_cap_session_time"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["capture_key", "revision_no"], name="pm_cap_key_rev"),
            models.UniqueConstraint(fields=["source_system_code", "source_record_key", "source_version_key", "source_line_key"], name="pm_cap_source_version"),
            models.CheckConstraint(condition=Q(revision_no__gt=0), name="pm_cap_positive_rev"),
            models.CheckConstraint(
                condition=Q(coverage_start_at__isnull=True, coverage_end_at__isnull=True) | Q(
                    coverage_start_at__isnull=False, coverage_end_at__isnull=False,
                    coverage_end_at__gte=F("coverage_start_at"), coverage_end_at__lte=F("captured_at"),
                ), name="pm_cap_coverage",
            ),
            confirmation_time_constraint("pm_cap_confirmed_time"),
        ]


class MetricCaptureValue(ProjectRecord):
    """原始字段及与指标定义匹配的单个类型化扩展值。"""

    capture = models.ForeignKey(MetricCapture, on_delete=models.PROTECT, related_name="values")
    metric_definition = models.ForeignKey(MetricDefinition, on_delete=models.PROTECT, related_name="+")
    decimal_value = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    integer_value = models.BigIntegerField(null=True, blank=True)
    text_value = models.CharField(max_length=255, null=True, blank=True)
    raw_label = models.CharField(max_length=128)
    raw_value = models.CharField(max_length=255, null=True, blank=True)
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_metric_capture_value"
        constraints = [
            models.UniqueConstraint(fields=["capture", "metric_definition"], name="pm_cap_value_definition"),
            models.CheckConstraint(
                condition=Q(decimal_value__isnull=True, integer_value__isnull=True)
                | Q(decimal_value__isnull=True, text_value__isnull=True)
                | Q(integer_value__isnull=True, text_value__isnull=True),
                name="pm_cap_value_type_exclusive",
            ),
        ]


class SessionMetric(ConfirmableRecord):
    """对实播一个半开区间固定其读数版本和已确认结果。"""

    session = models.ForeignKey("pm.LiveSession", on_delete=models.PROTECT, related_name="interval_metrics")
    metric_key = models.CharField(max_length=64)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    interval_start_at = models.DateTimeField()
    interval_end_at = models.DateTimeField()
    baseline_capture = models.ForeignKey(MetricCapture, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    end_capture = models.ForeignKey(MetricCapture, on_delete=models.PROTECT, related_name="+")
    gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    ad_spend = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    duration_seconds = models.PositiveIntegerField()
    roi = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    hourly_gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    calculation_version = models.CharField(max_length=64)
    calculation_snapshot = models.JSONField()
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_session_metric"
        indexes = [models.Index(fields=["session", "interval_start_at"], name="pm_smetric_session_from")]
        constraints = [
            models.UniqueConstraint(fields=["metric_key", "revision_no"], name="pm_smetric_key_rev"),
            models.CheckConstraint(condition=Q(revision_no__gt=0, interval_end_at__gt=F("interval_start_at")), name="pm_smetric_valid_window"),
            confirmation_time_constraint("pm_smetric_confirmed_time"),
        ]


class PerformanceAttribution(ConfirmableRecord):
    """固定实际参与段的经营来源版本及适用归因方法。"""

    class Method(models.TextChoices):
        HOST_SHARE = "HOST_SHARE", "已确认主播份额"
        WHOLE_SESSION = "WHOLE_SESSION", "全场口径待确认"
        MANUAL = "MANUAL", "人工确认"
        UNRESOLVED = "UNRESOLVED", "待确认"

    live_participant = models.ForeignKey("pm.LiveParticipant", on_delete=models.PROTECT, related_name="attributions")
    session_metric = models.ForeignKey(SessionMetric, on_delete=models.PROTECT, related_name="attributions")
    member = models.ForeignKey("pm.ProjectMember", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    metric_key = models.CharField(max_length=64)
    revision_no = models.PositiveIntegerField(default=1)
    supersedes = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    attribution_share = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    attributed_gmv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    attributed_ad_spend = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    attributed_gsv = models.DecimalField(max_digits=22, decimal_places=6, null=True, blank=True)
    gsv_source_capture = models.ForeignKey(MetricCapture, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    attributed_duration_seconds = models.PositiveIntegerField()
    attribution_method_code = models.CharField(max_length=32, choices=Method.choices)
    calculation_version = models.CharField(max_length=64)
    calculation_snapshot = models.JSONField()
    correction_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "pm_performance_attribution"
        constraints = [
            models.UniqueConstraint(fields=["live_participant", "metric_key", "revision_no"], name="pm_attr_part_metric_rev"),
            models.CheckConstraint(condition=Q(revision_no__gt=0), name="pm_attr_positive_rev"),
            models.CheckConstraint(
                condition=Q(gsv_source_capture__isnull=True, attributed_gsv__isnull=True)
                | Q(gsv_source_capture__isnull=False, attributed_gsv__isnull=False), name="pm_attr_gsv_evidence",
            ),
            confirmation_time_constraint("pm_attr_confirmed_time"),
        ]
