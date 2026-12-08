"""登记高阶指标原文与明确映射，按来源保留可复核版本。"""

import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef

from apps.pm.metrics_models import MetricCapture, MetricDefinition
from apps.pm.models import ConfirmationStatus
from apps.pm.services.metrics import (
    FIXED_READING_CODES, FUNNEL_SOURCE_SYSTEM, _optional_text, confirm_metric_capture, create_metric_definition,
    record_metric_capture, with_current_metric_capture, with_current_metric_capture_facts,
)
from apps.pm.services.operations import _get, _project_lock, _required_text
from .funnel_templates import validate_template


MAX_FIELDS = 50
SOURCE_FORMAT = "mboss-funnel-fields-v1"
FIELD_KEYS = {"raw_label", "raw_value", "raw_unit", "metric_definition_id", "value"}


def definition_data(row):
    """输出登记时使用的指标口径版本。"""
    return {"id": row.pk, "metric_code": row.metric_code, "name": row.name, "unit_code": row.unit_code,
            "value_kind_code": row.value_kind_code, "definition_version": row.definition_version,
            "definition_text": row.definition_text}


def source_fields(row):
    """保留原表顺序、原始单位和实际采用值。"""
    by_definition = {value.metric_definition_id: value for value in row.values.all()}
    fields = []
    for position, raw in enumerate(row.raw_payload["fields"], start=1):
        value = by_definition.get(raw["metric_definition_id"])
        adopted = None
        if value is not None:
            adopted = {
                MetricDefinition.Kind.DECIMAL: value.decimal_value,
                MetricDefinition.Kind.INTEGER: value.integer_value,
                MetricDefinition.Kind.TEXT: value.text_value,
            }[value.metric_definition.value_kind_code]
        fields.append({
            "position": position, "raw_label": raw["raw_label"], "raw_value": raw["raw_value"], "raw_unit": raw["raw_unit"],
            "mapping_status": "MAPPED" if value is not None else "UNMAPPED",
            "metric_definition": definition_data(value.metric_definition) if value is not None else None,
            "value": str(adopted) if adopted is not None else None,
        })
    return fields


def funnel_definitions(*, include_templates=False):
    """只提供明确记录的定义，固定指标继续使用各自专用字段。"""
    definitions = MetricDefinition.objects.filter(is_active=True)
    if not include_templates:
        definitions = definitions.exclude(metric_code__startswith="mboss_uv_",definition_version="UV1")
    return definitions.exclude(metric_code__in=FIXED_READING_CODES).exclude(
        definition_text__isnull=True,
    ).exclude(definition_text="").order_by("name", "metric_code", "-id")


def record_funnel_definition(*, metric_code, name, unit_code, value_kind_code, definition_version, definition_text, actor_id=None):
    """登记经办人明确给出的口径版本。来源登记不推算或汇总该指标。"""
    code = _required_text(metric_code, "metric_code", 48).lower()
    if re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code) is None or code in FIXED_READING_CODES:
        raise ValidationError({"metric_code": "请输入有效的指标代码，GMV、GSV 和投放消耗使用各自专用字段。"})
    return create_metric_definition(
        metric_code=code, name=name, unit_code=unit_code, value_kind_code=value_kind_code,
        definition_version=definition_version, definition_text=_required_text(definition_text, "definition_text", 4000),
        actor_id=actor_id,
    )


def funnel_sources(project_id):
    """返回可按物理 ID 读历史的专用来源及当前采用状态。"""
    sources = MetricCapture.objects.filter(project_id=project_id, source_system_code=FUNNEL_SOURCE_SYSTEM)
    newer = MetricCapture.objects.filter(capture_key=OuterRef("capture_key"), revision_no__gt=OuterRef("revision_no"))
    selected = sources.filter(pk=OuterRef("pk"))
    return sources.select_related("project_room__room").prefetch_related("values__metric_definition").annotate(
        has_newer=Exists(newer), is_current=Exists(with_current_metric_capture(selected)),
        is_fact_current=Exists(with_current_metric_capture_facts(selected)),
    )


def _source_fields(fields):
    if not isinstance(fields, list) or not 1 <= len(fields) <= MAX_FIELDS:
        raise ValidationError({"fields": f"请登记 1 至 {MAX_FIELDS} 条原始字段。"})
    originals = []
    identifiers = set()
    for field in fields:
        if not isinstance(field, dict) or field.keys() - FIELD_KEYS or "raw_label" not in field:
            raise ValidationError({"fields": "原始字段含未知内容或缺少标签。"})
        raw = {}
        for key, maximum in (("raw_label", 128), ("raw_value", 255), ("raw_unit", 64)):
            value = field.get(key)
            if value is not None and (not isinstance(value, str) or len(value) > maximum or "\x00" in value):
                raise ValidationError({"fields": f"原始字段的标签、值或单位超出范围（最多 {maximum} 字）。"})
            raw[key] = value
        _required_text(raw["raw_label"], "raw_label", 128)
        identifier = field.get("metric_definition_id")
        if identifier is not None:
            if type(identifier) is not int or not 1 <= identifier <= 2**63 - 1 or identifier in identifiers:
                raise ValidationError({"fields": "每个定义版本在一份来源中只可明确映射一次。"})
            identifiers.add(identifier)
        elif field.get("value") is not None:
            raise ValidationError({"fields": "标准化值须先选定指标定义版本。"})
        originals.append({**raw, "metric_definition_id": identifier})

    definitions = MetricDefinition.objects.in_bulk(identifiers)
    if len(definitions) != len(identifiers):
        raise ValidationError({"fields": "存在无法定位的指标定义版本。"})
    extensions = []
    for field, raw in zip(fields, originals, strict=True):
        definition = definitions.get(raw["metric_definition_id"])
        if definition is None:
            continue
        if not (definition.definition_text or "").strip():
            raise ValidationError({"fields": "所选指标定义版本缺少明确的口径说明。"})
        value = _optional_text(field.get("value"), "value", 255)
        if value is not None and definition.value_kind_code == MetricDefinition.Kind.INTEGER:
            if re.fullmatch(r"-?[0-9]{1,19}", value) is None:
                raise ValidationError({"fields": "已定义为整数的指标须输入整数。"})
            value = int(value)
        extensions.append({
            "metric_definition_id": definition.pk, "raw_label": raw["raw_label"], "raw_value": raw["raw_value"], "value": value,
        })
    return originals, extensions


@transaction.atomic
def record_funnel_source(*, project_id, scope_code, source_record_key, source_version_key, source_reference, captured_at,
                         fields, session_id=None, project_room_id=None, business_date=None, source_line_key="ROOT", supersedes_id=None,
                         correction_reason=None, confirm=False, actor_id=None, funnel_template=None):
    """以独立时点来源保存原文，追加修订时保持同一业务归属。"""
    if scope_code == MetricCapture.Scope.SESSION:
        valid_scope = session_id is not None and project_room_id is None and business_date is None
    else:
        valid_scope = (scope_code == MetricCapture.Scope.ROOM_DAY and session_id is None
                       and project_room_id is not None and business_date is not None)
    if not valid_scope:
        raise ValidationError({"scope_code": "请选择一个实际场次，或同时明确房间关联和业务日。"})
    if type(confirm) is not bool or (supersedes_id is None) != (correction_reason is None):
        raise ValidationError("更正须选择同一来源的前版并填写原因。")
    source_record_key = _required_text(source_record_key, "source_record_key", 128)
    originals, extensions = _source_fields(fields)
    if funnel_template is not None:
        if not isinstance(funnel_template,str):
            raise ValidationError("请选择已有的 UV 漏斗口径。")
        validate_template(funnel_template,[{**raw,"value":field.get("value")} for raw,field in zip(originals,fields)])
    if supersedes_id is not None:
        _project_lock(project_id)
        previous = _get(MetricCapture.objects.exclude(status_code=ConfirmationStatus.VOID), "supersedes_id",
                        pk=supersedes_id, project_id=project_id, source_system_code=FUNNEL_SOURCE_SYSTEM)
        if previous.source_record_key != source_record_key:
            raise ValidationError({"source_record_key": "更正须保留原来源编号。"})
    row = record_metric_capture(
        project_id=project_id, scope_code=scope_code, session_id=session_id, project_room_id=project_room_id,
        business_date=business_date, source_system_code=FUNNEL_SOURCE_SYSTEM, source_record_key=source_record_key,
        source_version_key=source_version_key, source_line_key=source_line_key, source_reference=_required_text(source_reference, "source_reference", 255),
        captured_at=captured_at, reading_kind_code=MetricCapture.ReadingKind.SNAPSHOT, parser_version=SOURCE_FORMAT,
        raw_payload={"fields": originals, **({"funnel_template":funnel_template} if funnel_template else {})},
        extension_values=extensions, supersedes_id=supersedes_id,
        correction_reason=correction_reason, actor_id=actor_id,
    )
    return confirm_metric_capture(row.pk, actor_id=actor_id) if confirm else row
