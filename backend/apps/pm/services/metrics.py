"""受控登记、确认与更正经营读数和个人业绩来源。"""

import json
from datetime import UTC, date
from decimal import Decimal, localcontext
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery, Sum

from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession, Project, ProjectRoom
from apps.pm.metrics_models import MetricCapture, MetricCaptureValue, MetricDefinition, PerformanceAttribution, SessionMetric
from apps.pm.services.live_fact_versions import with_current_live_participants, with_current_live_sessions
from apps.pm.services.operations import (
    _decimal, _elapsed_seconds, _get, _locked_session, _mark_confirmed, _project_lock, _required_text, _validate_times,
    _validate_time_scope,
)


SCOPE = MetricCapture.Scope
READING = MetricCapture.ReadingKind
METHOD = PerformanceAttribution.Method
CONFIRMED = ConfirmationStatus.CONFIRMED
INCOMPLETE = ConfirmationStatus.INCOMPLETE
DRAFT = ConfirmationStatus.DRAFT
CAPTURE_FIELDS = ("project_id", "project_room_id", "session_id", "live_participant_id", "scope_code")
FUNNEL_SOURCE_SYSTEM = "MANUAL_FUNNEL"
FIXED_READING_CODES = {"gmv", "gsv", "ad_spend"}
READING_SCALE = Decimal("0.000001")


def _encoded(data):
    try:
        return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationError("来源必须使用可存储的 JSON 记录。") from exc


def _digest(data):
    return sha256(_encoded(data).encode("utf-8")).hexdigest()


def _time(value):
    return value.astimezone(UTC).isoformat() if value is not None else None


def _decimal_text(value):
    return format(value, ".6f") if value is not None else None


def _nonnegative(value, field):
    value = _decimal(value, field, 22, 6)
    if value is not None and value < 0:
        raise ValidationError({field: "读数或归因值须为非负数。"})
    return value.copy_abs() if value is not None and value.is_zero() else value


def _optional_text(value, field, maximum):
    return _required_text(value, field, maximum) if value not in (None, "") else None


def _next_revision(query, supersedes_id, correction_reason):
    current = query.order_by("-revision_no").first()
    if current is None and supersedes_id is None:
        return None, 1
    if current is None or current.pk != supersedes_id:
        raise ValidationError("更正须引用同一业务记录的最新版本。")
    _required_text(correction_reason, "correction_reason", 4000)
    return current, current.revision_no + 1


def _require_latest(query, record):
    if query.filter(revision_no__gt=record.revision_no).exists():
        raise ValidationError("已有较新的版本，请核对后重新确认。")


def _capture_current(capture):
    if not with_current_metric_capture(MetricCapture.objects.filter(pk=capture.pk)).exists():
        raise ValidationError("新核算须采用已确认且尚未被更正的来源版本。")


def _newer_confirmed(model, key_fields, relation=""):
    """只用更新的已确认版本判断替代，保留仍可用的旧确认链。"""
    return Exists(model.objects.filter(
        status_code=CONFIRMED, revision_no__gt=OuterRef(f"{relation}revision_no"),
        **{field: OuterRef(f"{relation}{field}") for field in key_fields},
    ))


def _current_session_reference(field="session_id"):
    return Exists(with_current_live_sessions(LiveSession.objects.filter(pk=OuterRef(field))))


def _current_participant_reference(field="live_participant_id"):
    return Exists(with_current_live_participants(LiveParticipant.objects.filter(pk=OuterRef(field))))


def with_current_metric_capture_facts(queryset):
    """仅筛选当前确认的实播归属，独立房间日等读数不受实播版本影响。"""
    return queryset.filter(
        (Q(live_participant_id__isnull=True) & (Q(session_id__isnull=True) | Q(_current_session_reference())))
        | Q(_current_participant_reference()),
    )


def with_current_metric_capture(queryset):
    """筛选每个来源身份当前的已确认读数。"""
    return with_current_metric_capture_facts(queryset).filter(
        status_code=CONFIRMED,
    ).filter(~_newer_confirmed(MetricCapture, ("capture_key",)))


def _current_interval_sources(queryset, relation=""):
    baseline = f"{relation}baseline_capture"
    return queryset.filter(
        Q(**{f"{baseline}__isnull": True}) | Q(**{f"{baseline}__status_code": CONFIRMED}),
        **{f"{relation}end_capture__status_code": CONFIRMED},
    ).filter(
        ~_newer_confirmed(MetricCapture, ("capture_key",), f"{relation}end_capture__"),
        ~_newer_confirmed(MetricCapture, ("capture_key",), f"{baseline}__"),
    )


def with_current_session_metric(queryset):
    """筛选当前已确认区间及其仍为当前确认的读数链。"""
    return _current_interval_sources(queryset.filter(status_code=CONFIRMED)).filter(
        _current_session_reference(), ~_newer_confirmed(SessionMetric, ("metric_key",)),
    )


def with_current_performance_attribution(queryset):
    """筛选当前确认的归因、区间及其采用的全部读数链。"""
    return _current_interval_sources(queryset, "session_metric__").filter(
        Q(gsv_source_capture__isnull=True) | Q(gsv_source_capture__status_code=CONFIRMED),
        status_code=CONFIRMED, session_metric__status_code=CONFIRMED,
    ).filter(
        _current_participant_reference(),
        ~_newer_confirmed(PerformanceAttribution, ("live_participant_id", "metric_key")),
        ~_newer_confirmed(SessionMetric, ("metric_key",), "session_metric__"),
        ~_newer_confirmed(MetricCapture, ("capture_key",), "gsv_source_capture__"),
    )


def is_current_performance_attribution(attribution):
    """判断该已保存归因是否可供新核算采用。"""
    return attribution.pk is not None and with_current_performance_attribution(
        PerformanceAttribution.objects.filter(pk=attribution.pk),
    ).exists()


def _revisions_of(model, keys):
    return model.objects.filter(**{field: OuterRef(field) for field in keys}).order_by("-revision_no")


def _pending_reviews(rows, model, keys):
    newer = _revisions_of(model, keys).filter(revision_no__gt=OuterRef("revision_no"))
    return rows.filter(status_code=INCOMPLETE).filter(~Exists(newer))


def list_operating_reviews(*, project_id, limit):
    """按项目派生待补齐及已确认依赖被替代的记录，返回需操作的最新版本。"""
    captures = MetricCapture.objects.filter(project_id=project_id, scope_code__in=(
        SCOPE.SESSION, SCOPE.ROOM_DAY, SCOPE.PARTICIPANT,
    )).exclude(source_system_code=FUNNEL_SOURCE_SYSTEM)
    metrics = SessionMetric.objects.filter(session__project_room__project_id=project_id)
    attributions = PerformanceAttribution.objects.filter(live_participant__session__project_room__project_id=project_id)
    capture_keys, metric_keys, attribution_keys = ("capture_key",), ("metric_key",), ("live_participant_id", "metric_key")
    replaced_session = _newer_confirmed(LiveSession, ("session_key",), "session__")
    replaced_participant = _newer_confirmed(LiveParticipant, ("participant_key",), "live_participant__")
    replaced_participant_session = _newer_confirmed(LiveSession, ("session_key",), "live_participant__session__")
    obsolete_captures = Q(replaced_session) | Q(replaced_participant)
    obsolete_attributions = Q(replaced_participant_session) | Q(replaced_participant)
    reviews = []
    for row in _pending_reviews(captures, MetricCapture, capture_keys).exclude(obsolete_captures).order_by("-id")[:limit]:
        reason = "UNRESOLVED_READING" if row.reading_kind_code == READING.UNRESOLVED else "MISSING_SOURCE_VALUES"
        reviews.append(("captures", row.pk, row.pk, reason))
    for row in _pending_reviews(metrics, SessionMetric, metric_keys).exclude(replaced_session).order_by("-id")[:limit]:
        reviews.append(("metrics", row.pk, row.pk, row.calculation_snapshot.get("reason") or "MISSING_SOURCE_VALUES"))
    for row in _pending_reviews(attributions, PerformanceAttribution, attribution_keys).exclude(obsolete_attributions).order_by("-id")[:limit]:
        reviews.append(("attributions", row.pk, row.pk, "UNRESOLVED_ATTRIBUTION"))

    stale_metrics = metrics.filter(status_code=CONFIRMED).filter(~_newer_confirmed(SessionMetric, metric_keys))
    stale_metrics = stale_metrics.exclude(pk__in=with_current_session_metric(metrics).values("pk"))
    stale_attributions = attributions.filter(status_code=CONFIRMED).filter(~_newer_confirmed(PerformanceAttribution, attribution_keys))
    stale_attributions = stale_attributions.exclude(pk__in=with_current_performance_attribution(attributions).values("pk"))
    for kind, rows, obsolete, model, keys in (
        ("captures", captures, obsolete_captures, MetricCapture, capture_keys),
        ("metrics", metrics, Q(replaced_session), SessionMetric, metric_keys),
        ("attributions", attributions, obsolete_attributions, PerformanceAttribution, attribution_keys),
    ):
        historical = rows.filter(obsolete).exclude(status_code=ConfirmationStatus.VOID)
        # 只提示每条已失效来源链的最后一行；草稿也不能继续确认。
        newer = _revisions_of(model, keys).filter(revision_no__gt=OuterRef("revision_no")).exclude(status_code=ConfirmationStatus.VOID)
        for identifier in historical.filter(~Exists(newer)).order_by("-id").values_list("pk", flat=True)[:limit]:
            reviews.append((kind, identifier, None, "LIVE_FACT_SUPERSEDED"))
    for kind, query, model, keys in (
        ("metrics", stale_metrics.exclude(replaced_session), SessionMetric, metric_keys),
        ("attributions", stale_attributions.exclude(obsolete_attributions), PerformanceAttribution, attribution_keys),
    ):
        target = _revisions_of(model, keys).values("pk")[:1]
        for identifier, target_id in query.annotate(target_id=Subquery(target)).order_by("-id").values_list("pk", "target_id")[:limit]:
            reviews.append((kind, identifier, target_id, "SOURCE_SUPERSEDED"))
    return reviews


@transaction.atomic
def create_metric_definition(*, metric_code, name, unit_code, value_kind_code, aggregation_code="UNRESOLVED",
                             definition_version, definition_text=None, actor_id=None):
    """登记可供扩展读数引用的独立口径版本。"""

    code = _required_text(metric_code, "metric_code", 48).lower()
    definition = MetricDefinition(
        metric_code=code, name=_required_text(name, "name", 64), unit_code=_required_text(unit_code, "unit_code", 32),
        value_kind_code=value_kind_code, aggregation_code=aggregation_code,
        definition_version=_required_text(definition_version, "definition_version", 32),
        definition_text=_optional_text(definition_text, "definition_text", 4000),
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    definition.full_clean()
    definition.save()
    return definition


def _capture_scope(project, scope_code, project_room_id, session_id, live_participant_id, business_date):
    if scope_code not in SCOPE.values or (business_date is not None and type(business_date) is not date):
        raise ValidationError("请选择有效的来源范围和业务日。")
    if scope_code == SCOPE.PARTICIPANT:
        participant = _get(LiveParticipant.objects.select_related("session"), "live_participant_id", pk=live_participant_id)
        if session_id not in (None, participant.session_id):
            raise ValidationError("来源实播与实际参与段不一致。")
        session_id = participant.session_id
    elif live_participant_id is not None:
        raise ValidationError("仅参与段来源可登记实际参与关系。")

    if scope_code in (SCOPE.SESSION, SCOPE.PARTICIPANT):
        session = _get(LiveSession.objects.select_related("project_room"), "session_id", pk=session_id, project_room__project=project)
        if project_room_id not in (None, session.project_room_id):
            raise ValidationError("来源直播间与实播关联不一致。")
        if business_date is not None and session.business_date not in (None, business_date):
            raise ValidationError("来源业务日与实播确认归属不一致。")
        return session.project_room_id, session.pk, live_participant_id, business_date or session.business_date

    if session_id is not None:
        raise ValidationError("非实播来源不能填写实播标识。")
    if scope_code == SCOPE.ROOM_DAY:
        room = _get(ProjectRoom.objects, "project_room_id", pk=project_room_id, project=project, status_code=CONFIRMED)
        if business_date is None or business_date < room.valid_from or (room.valid_to and business_date >= room.valid_to):
            raise ValidationError("直播间日读数须对应关联有效期内的业务日。")
    elif project_room_id is not None or (scope_code == SCOPE.PROJECT_DAY and business_date is None):
        raise ValidationError("项目日来源须登记业务日，所选范围不能包含直播间。")
    return project_room_id, None, None, business_date


def _require_capture_facts(session_id, participant_id, *, allow_initial_draft=False):
    if session_id is None:
        return
    sessions = LiveSession.objects.filter(pk=session_id)
    if not with_current_live_sessions(sessions).exists() and not (
        allow_initial_draft and sessions.filter(revision_no=1, status_code__in=(DRAFT, INCOMPLETE)).exists()
    ):
        raise ValidationError({"session_id": "请重新选择当前已确认的实播场次。"})
    if participant_id is not None:
        participants = LiveParticipant.objects.filter(pk=participant_id)
        if not with_current_live_participants(participants).exists() and not (
            allow_initial_draft and participants.filter(revision_no=1, status_code__in=(DRAFT, INCOMPLETE)).exists()
        ):
            raise ValidationError({"live_participant_id": "请重新选择当前已确认的实际参与段。"})


def _coverage(kind, captured_at, start, end, series_key):
    _validate_times(captured_at, None, "captured_at")
    if kind not in READING.values:
        raise ValidationError("请选择有效的读数类型。")
    if start is None and end is None and kind in (READING.SNAPSHOT, READING.UNRESOLVED):
        return
    _validate_times(start, None, "coverage_start_at")
    _validate_times(end, None, "coverage_end_at")
    if start > end or end > captured_at or (kind == READING.INTERVAL and start == end):
        raise ValidationError("读数覆盖区间无效。")
    if kind == READING.CUMULATIVE and not series_key:
        raise ValidationError("累计读数须记录来源序列标识。")


def _extensions(values, *, allow_inactive=False, inherited_ids=()):
    if not isinstance(values, list) or len(values) > 50:
        raise ValidationError("扩展读数须为最多 50 项的列表。")
    rows = {}
    codes = set()
    typed_fields = {
        MetricDefinition.Kind.DECIMAL: "decimal_value",
        MetricDefinition.Kind.INTEGER: "integer_value",
        MetricDefinition.Kind.TEXT: "text_value",
    }
    for entry in values:
        allowed = {"metric_definition_id", "raw_label", "raw_value", "value", "correction_reason"}
        if not isinstance(entry, dict) or set(entry) - allowed or not {"metric_definition_id", "raw_label"} <= entry.keys():
            raise ValidationError("扩展读数须明确指标定义及原始字段名。")
        identifier = entry["metric_definition_id"]
        if type(identifier) is not int or identifier <= 0 or identifier in rows:
            raise ValidationError("同一来源中的扩展指标定义不能重复。")
        definitions = MetricDefinition.objects.all() if allow_inactive or identifier in inherited_ids else MetricDefinition.objects.filter(is_active=True)
        definition = _get(definitions, "metric_definition_id", pk=identifier)
        code = definition.metric_code.casefold()
        if code in FIXED_READING_CODES:
            raise ValidationError("固定指标须在来源读数的专用字段中登记。")
        if code in codes:
            raise ValidationError("同一来源同一指标只能采用一个定义版本。")
        codes.add(code)
        kind = definition.value_kind_code
        value = entry.get("value")
        if kind == MetricDefinition.Kind.DECIMAL:
            value = _decimal(value, "value", 22, 6)
        elif kind == MetricDefinition.Kind.INTEGER:
            if value is not None and (type(value) is not int or not -2**63 <= value < 2**63):
                raise ValidationError("该读数须为整数。")
        else:
            value = _optional_text(value, "value", 255)
        rows[identifier] = {
            "metric_definition_id": identifier, typed_fields[kind]: value,
            "raw_label": _required_text(entry["raw_label"], "raw_label", 128),
            "raw_value": _optional_text(entry.get("raw_value"), "raw_value", 255),
            "correction_reason": _optional_text(entry.get("correction_reason"), "correction_reason", 4000),
        }
    return list(sorted(rows.values(), key=lambda row: row["metric_definition_id"]))


@transaction.atomic
def record_metric_capture(*, project_id, scope_code, captured_at, reading_kind_code, source_record_key, source_version_key,
                          source_system_code="MANUAL", source_line_key="ROOT", project_room_id=None, session_id=None,
                          live_participant_id=None, business_date=None, series_key=None, coverage_start_at=None,
                          coverage_end_at=None, gmv=None, ad_spend=None, gsv=None, raw_payload=None, extension_values=None,
                          source_reference=None, source_file_id=None, parser_version=None, parsed_payload=None,
                          supersedes_id=None, correction_reason=None, actor_id=None, validate_only=False):
    """幂等保存原始来源版本，修订保留原归属及全部历史。

    CSV 预检通过 validate_only 复用校验。返回已有匹配版本或尚未写入的候选。
    """

    project = _get(Project.objects, "project_id", pk=project_id) if validate_only else _project_lock(project_id)
    project_room_id, session_id, live_participant_id, business_date = _capture_scope(
        project, scope_code, project_room_id, session_id, live_participant_id, business_date,
    )
    scope = {
        "project_id": project.pk, "project_room_id": project_room_id, "session_id": session_id,
        "live_participant_id": live_participant_id, "scope_code": scope_code,
    }
    identity = {
        "source_system_code": _required_text(source_system_code, "source_system_code", 32).upper(),
        "source_record_key": _required_text(source_record_key, "source_record_key", 128),
        "source_line_key": _required_text(source_line_key, "source_line_key", 64),
    }
    capture_key = _digest([value.casefold() for value in identity.values()])
    identity["source_version_key"] = _required_text(source_version_key, "source_version_key", 64)
    existing = MetricCapture.objects.filter(**identity).first()
    series_key = _optional_text(series_key, "series_key", 128)
    _coverage(reading_kind_code, captured_at, coverage_start_at, coverage_end_at, series_key)
    values = {"gmv": _nonnegative(gmv, "gmv"), "ad_spend": _nonnegative(ad_spend, "ad_spend"), "gsv": _decimal(gsv, "gsv", 22, 6)}
    raw = {} if raw_payload is None else raw_payload
    if not isinstance(raw, dict) or (parsed_payload is not None and not isinstance(parsed_payload, dict)):
        raise ValidationError("来源原文及解析候选须为结构化对象。")
    if len(_encoded([raw, parsed_payload]).encode("utf-8")) > 64 * 1024:
        raise ValidationError("来源原文及解析候选超过保存上限。")
    inherited_ids = ()
    if extension_values and supersedes_id and existing is None:
        inherited_ids = set(MetricCaptureValue.objects.filter(capture_id=supersedes_id, capture__capture_key=capture_key)
                            .values_list("metric_definition_id", flat=True))
    extensions = _extensions([] if extension_values is None else extension_values, allow_inactive=existing is not None, inherited_ids=inherited_ids)
    reference = _optional_text(source_reference, "source_reference", 255)
    parser = _optional_text(parser_version, "parser_version", 64)
    reason = _optional_text(correction_reason, "correction_reason", 4000)
    fingerprint = _digest({
        **scope, "business_date": business_date.isoformat() if business_date else None,
        "captured_at": _time(captured_at), "reading_kind": reading_kind_code, "series_key": series_key,
        "coverage_start": _time(coverage_start_at), "coverage_end": _time(coverage_end_at),
        "values": {key: _decimal_text(value) for key, value in values.items()},
        "extensions": [{key: _decimal_text(value) if key == "decimal_value" else value for key, value in row.items()} for row in extensions],
        "raw": raw, "parsed": parsed_payload, "reference": reference, "parser": parser,
        "file": source_file_id, "supersedes": supersedes_id, "reason": reason,
    })
    if existing:
        if existing.source_fingerprint != fingerprint:
            raise ValidationError("同一来源版本已登记，内容不同须新增来源修订。")
        return existing

    _require_capture_facts(session_id, live_participant_id, allow_initial_draft=True)
    previous, revision_no = _next_revision(MetricCapture.objects.filter(capture_key=capture_key), supersedes_id, reason)
    if previous and (
        any(getattr(previous, field) != scope[field] for field in CAPTURE_FIELDS)
        or (scope_code == SCOPE.ROOM_DAY and previous.business_date != business_date)
    ):
        raise ValidationError("更正不能改变来源读数的业务范围或房间业务日。")
    has_value = any(value is not None for value in values.values()) or any(
        any(row.get(key) is not None for key in ("decimal_value", "integer_value", "text_value")) for row in extensions
    )
    pending = not has_value or reading_kind_code == READING.UNRESOLVED or scope_code == SCOPE.EXTERNAL_ACCOUNT
    defaults = {
        **scope, **values, "capture_key": capture_key, "revision_no": revision_no, "supersedes": previous,
        "captured_at": captured_at, "business_date": business_date, "series_key": series_key,
        "coverage_start_at": coverage_start_at, "coverage_end_at": coverage_end_at, "reading_kind_code": reading_kind_code,
        "source_fingerprint": fingerprint, "source_reference": reference, "source_file_id": source_file_id,
        "parser_version": parser, "raw_payload": raw, "parsed_payload": parsed_payload, "correction_reason": reason,
        "status_code": INCOMPLETE if pending else DRAFT, "created_by_id": actor_id, "updated_by_id": actor_id,
    }
    if validate_only:
        return MetricCapture(**identity, **defaults)
    capture, created = MetricCapture.objects.get_or_create(**identity, defaults=defaults)
    if not created:
        if capture.source_fingerprint != fingerprint:
            raise ValidationError("同一来源版本已登记，内容不同须新增来源修订。")
        return capture
    MetricCaptureValue.objects.bulk_create([
        MetricCaptureValue(capture=capture, **row, created_by_id=actor_id, updated_by_id=actor_id) for row in extensions
    ])
    return capture


@transaction.atomic
def revise_metric_capture(*, project_id, capture_id, source_version_key, correction_reason,
                          captured_at, reading_kind_code, coverage_start_at=None, coverage_end_at=None,
                          series_key=None, gmv=None, gsv=None, ad_spend=None, actor_id=None, continue_after_void=False):
    """以旧行身份提交同范围更正，保留原文件、原始证据及扩展指标。"""
    _project_lock(project_id)
    previous = _get(MetricCapture.objects, "capture_id", pk=capture_id, project_id=project_id)
    if previous.status_code == ConfirmationStatus.VOID:
        raise ValidationError("已作废的来源不能从经营页面更正。")
    predecessor = previous
    if continue_after_void and previous.status_code == CONFIRMED:
        versions = MetricCapture.objects.filter(capture_key=previous.capture_key)
        latest = versions.order_by("-revision_no").first()
        if latest.status_code == ConfirmationStatus.VOID and not versions.filter(
            status_code=CONFIRMED, revision_no__gt=previous.revision_no
        ).exists():
            predecessor = latest
    old_values = previous.values.select_related("metric_definition")
    extensions = [{
        "metric_definition_id": row.metric_definition_id,
        "raw_label": row.raw_label, "raw_value": row.raw_value,
        "value": {"DECIMAL": row.decimal_value, "INTEGER": row.integer_value, "TEXT": row.text_value}[
            row.metric_definition.value_kind_code
        ],
        "correction_reason": row.correction_reason,
    } for row in old_values]
    return record_metric_capture(
        **{field: getattr(previous, field) for field in CAPTURE_FIELDS}, business_date=previous.business_date,
        source_system_code=previous.source_system_code, source_record_key=previous.source_record_key,
        source_line_key=previous.source_line_key, source_version_key=source_version_key,
        captured_at=captured_at, reading_kind_code=reading_kind_code, coverage_start_at=coverage_start_at,
        coverage_end_at=coverage_end_at, series_key=series_key, gmv=gmv, gsv=gsv, ad_spend=ad_spend,
        raw_payload=previous.raw_payload, parsed_payload=previous.parsed_payload, extension_values=extensions,
        source_reference=previous.source_reference, source_file_id=previous.source_file_id,
        parser_version=previous.parser_version, supersedes_id=predecessor.pk,
        correction_reason=correction_reason, actor_id=actor_id,
    )


@transaction.atomic
def confirm_metric_capture(capture_id, *, actor_id=None):
    """确认最新可用读数，保留尚待核对的未定义口径。"""

    record = _get(MetricCapture.objects.only("project_id"), "capture_id", pk=capture_id)
    _project_lock(record.project_id)
    capture = _get(MetricCapture.objects.select_for_update(), "capture_id", pk=capture_id)
    if capture.status_code == CONFIRMED:
        return capture
    if capture.status_code != DRAFT:
        raise ValidationError("来源读数仍缺少可确认的指标或口径。")
    _require_latest(MetricCapture.objects.filter(capture_key=capture.capture_key), capture)
    _require_capture_facts(capture.session_id, capture.live_participant_id)
    return _mark_confirmed(capture, actor_id)


def _room_capture(capture_id, session):
    ordinary_readings = MetricCapture.objects.exclude(source_system_code=FUNNEL_SOURCE_SYSTEM)
    capture = _get(ordinary_readings, "capture_id", pk=capture_id, project_room_id=session.project_room_id)
    if not (
        capture.scope_code == SCOPE.SESSION and capture.session_id == session.pk
        or capture.scope_code == SCOPE.ROOM_DAY and capture.business_date == session.business_date
    ):
        raise ValidationError("区间读数须属于本实播或同一房间的同一业务日。")
    _capture_current(capture)
    return capture


def _delta(baseline, end, key):
    before, after = getattr(baseline, key), getattr(end, key)
    if before is None or after is None:
        return None, False
    value = after - before
    return (None, True) if value < 0 else (value, False)


def _interval_readings(start, end, baseline, final):
    snapshot = {
        "baseline_capture_id": baseline.pk if baseline else None,
        "end_capture_id": final.pk,
        "source_values": {
            label: {key: _decimal_text(getattr(capture, key)) for key in ("gmv", "ad_spend", "gsv")} if capture else None
            for label, capture in (("baseline", baseline), ("end", final))
        },
        "roi_status": INCOMPLETE,
        "hourly_gmv_status": INCOMPLETE,
    }
    if baseline is None and final.reading_kind_code == READING.CUMULATIVE:
        snapshot["reason"] = "MISSING_BASELINE"
        return {"gmv": None, "ad_spend": None, "gsv": None}, snapshot, INCOMPLETE
    if baseline is None:
        if final.reading_kind_code != READING.INTERVAL or (final.coverage_start_at, final.coverage_end_at) != (start, end):
            raise ValidationError("直接区间读数须明确覆盖所选实播区间。")
        values = {"gmv": final.gmv, "ad_spend": final.ad_spend, "gsv": final.gsv}
    else:
        identity_fields = ("scope_code", "session_id", "business_date", "source_system_code", "series_key", "coverage_start_at")
        if (
            final.reading_kind_code != READING.CUMULATIVE or baseline.reading_kind_code != READING.CUMULATIVE
            or not final.series_key or final.coverage_start_at is None
            or any(getattr(final, field) != getattr(baseline, field) for field in identity_fields)
            or baseline.coverage_end_at != start or final.coverage_end_at != end
        ):
            raise ValidationError("累计读数须采用同一已确认统计范围、共同累计起点及准确的区间端点。")
        gmv, gmv_reset = _delta(baseline, final, "gmv")
        ad_spend, spend_reset = _delta(baseline, final, "ad_spend")
        values = {"gmv": gmv, "ad_spend": ad_spend, "gsv": None}
        if gmv_reset or spend_reset:
            snapshot["reason"] = "COUNTER_RESET"
    snapshot["values"] = {key: _decimal_text(value) for key, value in values.items()}
    pending = "reason" in snapshot or all(value is None for value in values.values())
    if pending:
        snapshot.setdefault("reason", "MISSING_SOURCE_VALUES")
    return values, snapshot, INCOMPLETE if pending else DRAFT


@transaction.atomic
def record_session_metric(*, session_id, interval_start_at, interval_end_at, end_capture_id, baseline_capture_id=None,
                          reported_roi=None, roi_source_reference=None, supersedes_id=None, correction_reason=None, actor_id=None):
    """固定区间读数及明确报送的同区间 ROI，保留版本和来源说明。"""

    session = _locked_session(session_id)
    _validate_times(interval_start_at, interval_end_at, "interval_end_at")
    if (
        session.status_code != CONFIRMED or session.actual_end_at is None or interval_end_at is None
        or interval_start_at < session.actual_start_at or interval_end_at > session.actual_end_at
    ):
        raise ValidationError("经营区间必须位于已确认实播期间内。")
    key = _digest([session.pk, _time(interval_start_at), _time(interval_end_at)])
    query = SessionMetric.objects.filter(metric_key=key)
    roi = _decimal(reported_roi, "reported_roi", 22, 6)
    roi_reference = _optional_text(roi_source_reference, "roi_source_reference", 255)
    if (roi is None) != (roi_reference is None):
        raise ValidationError("区间 ROI 和同区间来源说明须一并提供。")
    same = query.filter(baseline_capture_id=baseline_capture_id, end_capture_id=end_capture_id, roi=roi).order_by("-revision_no").first()
    roi_source = {"value": _decimal_text(roi), "reference": roi_reference} if roi is not None else None
    if (same and same.calculation_snapshot.get("roi_source") == roi_source
        and (supersedes_id is None or same.supersedes_id == supersedes_id)):
        return same
    _require_capture_facts(session.pk, None)
    previous, revision_no = _next_revision(query, supersedes_id, correction_reason)
    final = _room_capture(end_capture_id, session)
    baseline = _room_capture(baseline_capture_id, session) if baseline_capture_id is not None else None
    values, snapshot, status = _interval_readings(interval_start_at, interval_end_at, baseline, final)
    if roi_source is not None:
        snapshot["roi_source"] = roi_source
        snapshot["roi_status"] = "REPORTED"
    return SessionMetric.objects.create(
        session=session, metric_key=key, revision_no=revision_no, supersedes=previous,
        interval_start_at=interval_start_at, interval_end_at=interval_end_at, baseline_capture=baseline, end_capture=final,
        duration_seconds=_elapsed_seconds(interval_start_at, interval_end_at), calculation_version="PM_INTERVAL_V1",
        calculation_snapshot=snapshot, correction_reason=correction_reason, status_code=status, roi=roi,
        created_by_id=actor_id, updated_by_id=actor_id, **values,
    )


@transaction.atomic
def confirm_session_metric(metric_id, *, actor_id=None):
    """在同一项目锁内确认不重复覆盖的经营区间。"""

    reference = _get(SessionMetric.objects.only("session_id"), "metric_id", pk=metric_id)
    session = _locked_session(reference.session_id)
    record = _get(SessionMetric.objects.select_for_update(), "metric_id", pk=metric_id)
    if record.status_code == CONFIRMED:
        return record
    if record.status_code != DRAFT or session.status_code != CONFIRMED:
        raise ValidationError("经营区间缺少确认来源或存在累计重置。")
    _require_latest(SessionMetric.objects.filter(metric_key=record.metric_key), record)
    _require_capture_facts(session.pk, None)
    _room_capture(record.end_capture_id, session)
    if record.baseline_capture_id:
        _room_capture(record.baseline_capture_id, session)
    if SessionMetric.objects.filter(
        session__project_room_id=session.project_room_id, status_code=CONFIRMED,
        interval_start_at__lt=record.interval_end_at, interval_end_at__gt=record.interval_start_at,
    ).filter(_current_session_reference()).exclude(metric_key=record.metric_key).exists():
        raise ValidationError("同一房间已有确认的经营区间覆盖该时段。")
    return _mark_confirmed(record, actor_id)


def _attribution_inputs(participant, metric):
    if (
        participant.session_id != metric.session_id or participant.status_code != CONFIRMED or not participant.member_id
        or participant.left_at is None or participant.joined_at > metric.interval_start_at or participant.left_at < metric.interval_end_at
        or metric.status_code != CONFIRMED
    ):
        raise ValidationError("归因须引用同场已确认经营区间及完整覆盖该区间的实际参与段。")
    _require_capture_facts(participant.session_id, participant.pk)
    member = participant.member
    if (
        member.employee_id != participant.employee_id or member.role_code != participant.role_code
        or member.project_room_id != participant.session.project_room_id or member.status_code != CONFIRMED
    ):
        raise ValidationError("归因的员工、角色或直播间与实际参与关系不一致。")
    _validate_time_scope(metric.interval_start_at, metric.interval_end_at, member.valid_from, member.valid_to, "member_id")
    if SessionMetric.objects.filter(metric_key=metric.metric_key, revision_no__gt=metric.revision_no, status_code=CONFIRMED).exists():
        raise ValidationError("新归因须使用该经营区间的当前确认版本。")
    _room_capture(metric.end_capture_id, participant.session)
    if metric.baseline_capture_id:
        _room_capture(metric.baseline_capture_id, participant.session)


def _gsv_source(source_id, participant, metric):
    if source_id is None:
        return None
    capture = _get(MetricCapture.objects, "gsv_source_capture_id", pk=source_id, live_participant=participant, scope_code=SCOPE.PARTICIPANT)
    _capture_current(capture)
    if (
        capture.session_id != metric.session_id or capture.gsv is None or capture.reading_kind_code != READING.INTERVAL
        or (capture.coverage_start_at, capture.coverage_end_at) != (metric.interval_start_at, metric.interval_end_at)
    ):
        raise ValidationError("个人 GSV 须来自该参与段及同区间的已确认个人 GSV 来源。")
    return capture


@transaction.atomic
def record_performance_attribution(*, live_participant_id, session_metric_id, attribution_method_code,
                                   attributed_gmv=None, attributed_ad_spend=None, gsv_source_capture_id=None,
                                   attribution_note=None, supersedes_id=None, correction_reason=None, actor_id=None):
    """登记个人归因及其依据，保留待确认方法及缺失指标。"""

    reference = _get(LiveParticipant.objects.only("session_id"), "live_participant_id", pk=live_participant_id)
    _locked_session(reference.session_id)
    participant = _get(LiveParticipant.objects.select_related("member", "session"), "live_participant_id", pk=live_participant_id)
    metric = _get(SessionMetric.objects, "session_metric_id", pk=session_metric_id)
    if attribution_method_code not in METHOD.values:
        raise ValidationError("请选择已知的归因方法。")
    method = attribution_method_code
    note = _optional_text(attribution_note, "attribution_note", 4000)
    gmv = _nonnegative(attributed_gmv, "attributed_gmv")
    ad_spend = _nonnegative(attributed_ad_spend, "attributed_ad_spend")
    snapshot = {"method": method, "note": note, "gmv_input": _decimal_text(gmv), "ad_spend_input": _decimal_text(ad_spend),
                "gsv_status": CONFIRMED if gsv_source_capture_id is not None else INCOMPLETE}
    query = PerformanceAttribution.objects.filter(live_participant=participant, metric_key=metric.metric_key)
    same = query.filter(
        session_metric=metric, gsv_source_capture_id=gsv_source_capture_id, calculation_snapshot=snapshot,
    ).order_by("-revision_no").first()
    if same and (supersedes_id is None or same.supersedes_id == supersedes_id):
        return same
    _attribution_inputs(participant, metric)
    previous, revision_no = _next_revision(query, supersedes_id, correction_reason)
    source = _gsv_source(gsv_source_capture_id, participant, metric)
    share = None
    pending = method in (METHOD.UNRESOLVED, METHOD.WHOLE_SESSION)
    if method == METHOD.HOST_SHARE:
        if participant.role_code != "HOST" or participant.performance_share is None or gmv is not None:
            raise ValidationError("主播份额方法须使用已确认的主播份额和区间 GMV。")
        share = participant.performance_share
        if metric.gmv is not None:
            with localcontext() as context:
                context.prec = 40
                product = metric.gmv * share
                stored_product = product.quantize(READING_SCALE)
            if product != stored_product:
                pending = True
            else:
                gmv = stored_product
    if (method == METHOD.MANUAL and (gmv is not None or ad_spend is not None) or ad_spend is not None) and not note:
        raise ValidationError("人工归因值须登记可复核依据。")
    if gmv is not None and metric.gmv is not None and gmv > metric.gmv:
        raise ValidationError("归因 GMV 不能超过所引用区间的确认 GMV。")
    if ad_spend is not None and metric.ad_spend is not None and ad_spend > metric.ad_spend:
        raise ValidationError("归因消耗不能超过所引用区间的确认消耗。")
    return PerformanceAttribution.objects.create(
        live_participant=participant, metric_key=metric.metric_key, session_metric=metric, member=participant.member,
        revision_no=revision_no, supersedes=previous, attribution_share=share, attributed_gmv=gmv,
        attributed_ad_spend=ad_spend, attributed_gsv=source.gsv if source else None, gsv_source_capture=source,
        attributed_duration_seconds=metric.duration_seconds, attribution_method_code=method,
        calculation_version="PM_ATTRIBUTION_V1", calculation_snapshot=snapshot, correction_reason=correction_reason,
        status_code=INCOMPLETE if pending else DRAFT, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def confirm_performance_attribution(attribution_id, *, actor_id=None):
    """确认个人归因的可用值，不把未确认的个人 GSV 转成零。"""

    reference = _get(PerformanceAttribution.objects.select_related("live_participant"), "attribution_id", pk=attribution_id)
    _locked_session(reference.live_participant.session_id)
    record = _get(PerformanceAttribution.objects.select_related("live_participant", "session_metric"), "attribution_id", pk=attribution_id)
    if record.status_code == CONFIRMED:
        return record
    if record.status_code != DRAFT:
        raise ValidationError("归因口径或计算精度仍待确认。")
    _require_latest(PerformanceAttribution.objects.filter(live_participant=record.live_participant, metric_key=record.metric_key), record)
    _attribution_inputs(record.live_participant, record.session_metric)
    _gsv_source(record.gsv_source_capture_id, record.live_participant, record.session_metric)
    if record.live_participant.role_code == "HOST" and record.attributed_gmv is not None and record.session_metric.gmv is not None:
        newer = PerformanceAttribution.objects.filter(
            live_participant_id=OuterRef("live_participant_id"), metric_key=record.metric_key,
            status_code=CONFIRMED, revision_no__gt=OuterRef("revision_no"),
        )
        total = PerformanceAttribution.objects.filter(
            session_metric=record.session_metric, live_participant__role_code="HOST", status_code=CONFIRMED,
        ).exclude(live_participant=record.live_participant).filter(
            _current_participant_reference(), ~Exists(newer),
        ).aggregate(total=Sum("attributed_gmv"))["total"]
        if (total or Decimal(0)) + record.attributed_gmv > record.session_metric.gmv:
            raise ValidationError("该区间已确认的主播归因 GMV 合计不能超过区间确认值。")
    return _mark_confirmed(record, actor_id)
