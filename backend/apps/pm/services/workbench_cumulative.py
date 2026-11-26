"""把经办人核对的两次累计读数登记为原始凭据，复用经营区间的差量与版本核算。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from .metrics import confirm_metric_capture, record_metric_capture, record_session_metric
from ..workbench_params import instant

SOURCE = "MBOSS_WORKBENCH_CUMULATIVE"
METRICS = ("gmv", "ad_spend")


def source(row):
    return row.baseline_capture_id is not None and row.end_capture.source_system_code == SOURCE


def evidence(row, fields):
    """只按区间原单上已授予的明文字段返回累计依据。"""
    if fields.get("source_reference") != "PLAIN" or not source(row):
        return None
    closing, opening = row.end_capture, row.baseline_capture
    result = {
        "series": closing.series_key,
        "since": closing.coverage_start_at,
        "reference": closing.source_reference,
    }
    for name in METRICS:
        if fields.get(name) == "PLAIN" and getattr(opening, name) is not None:
            result[name] = {
                "opening": format(getattr(opening, name), "f"),
                "closing": format(getattr(closing, name), "f"),
            }
    return result


@transaction.atomic
def register_cumulative(session, start, end, values, origin, actor_id, *, prior=None):
    """两张原始凭据与区间草稿共用事务，任一端缺失、回跳或幂等冲突时整体回滚。"""
    meta = values.get("source_reference")
    if not isinstance(meta, dict) or set(meta) != {"series", "since", "reference"}:
        raise ValidationError("请填写平台累计序列、累计起点及原始来源依据。")
    series, note = meta["series"], meta["reference"]
    if not isinstance(note, str) or not note.strip() or not isinstance(series, str) or not series.strip():
        raise ValidationError("累计序列及原始依据不能为空。")
    since = instant(meta["since"])
    if since > start:
        raise ValidationError("累计起点须早于或等于本区间开始。")
    if prior and (
        not source(prior)
        or since != prior.end_capture.coverage_start_at
        or series.strip() != prior.end_capture.series_key
    ):
        raise ValidationError("更正累计读数须保留原序列与累计起点。")
    pairs = {}
    for name in METRICS:
        if name not in values and prior and getattr(prior.baseline_capture, name) is not None:
            pairs[name] = {
                "opening": getattr(prior.baseline_capture, name),
                "closing": getattr(prior.end_capture, name),
            }
            continue
        if name not in values:
            continue
        pair = values[name]
        if (
            not isinstance(pair, dict)
            or set(pair) != {"opening", "closing"}
            or any(v is None or v == "" for v in pair.values())
        ):
            raise ValidationError("填写的每项金额都须同时提供期初与期末读数。")
        pairs[name] = pair
    if not pairs:
        raise ValidationError("请登记至少一项指标的期初与期末读数。")
    readings = []
    for boundary, moment in (("opening", start), ("closing", end)):
        capture = record_metric_capture(
            project_id=session.project_room.project_id,
            session_id=session.pk,
            scope_code="SESSION",
            reading_kind_code="CUMULATIVE",
            source_system_code=SOURCE,
            source_record_key=origin,
            source_version_key="1",
            source_line_key=boundary,
            captured_at=moment,
            coverage_start_at=since,
            coverage_end_at=moment,
            series_key=series,
            source_reference=note,
            actor_id=actor_id,
            **{name: pair[boundary] for name, pair in pairs.items()},
        )
        readings.append(confirm_metric_capture(capture.pk, actor_id=actor_id))
    interval = record_session_metric(
        session_id=session.pk,
        interval_start_at=start,
        interval_end_at=end,
        baseline_capture_id=readings[0].pk,
        end_capture_id=readings[1].pk,
        supersedes_id=prior.pk if prior else None,
        correction_reason=values.get("correction_reason"),
        actor_id=actor_id,
    )
    if interval.calculation_snapshot.get("reason") == "COUNTER_RESET":
        raise ValidationError("期末累计小于期初，请核对来源或按计数重置时点拆分区间。")
    return interval
