"""将经办人核对的区间读数和个人来源交给原有实播版本服务。"""

from django.core.exceptions import ValidationError
from django.db import transaction
from .metrics import (confirm_metric_capture, record_metric_capture, record_performance_attribution,
                      record_session_metric)


def capture(session, start, end, origin, note, actor_id, *, participant=None, **values):
    """仅保存明确覆盖所选区间的读数；个人 GSV 始终绑定到实际参与人。"""
    if not isinstance(note, str) or not note.strip():
        raise ValidationError("请填写本次区间读数的原始依据。")
    row = record_metric_capture(
        project_id=session.project_room.project_id, session_id=session.pk,
        live_participant_id=participant.pk if participant else None,
        scope_code="PARTICIPANT" if participant else "SESSION", coverage_start_at=start, coverage_end_at=end,
        captured_at=end, reading_kind_code="INTERVAL", source_system_code="MBOSS_WORKBENCH",
        source_record_key=origin, source_version_key="1", source_reference=note, actor_id=actor_id, **values,
    )
    return confirm_metric_capture(row.pk, actor_id=actor_id)


@transaction.atomic
def register_interval(session, start, end, values, origin, actor_id, *, prior=None):
    """原始依据和区间草稿原子登记；确认区间仍是独立的工作台动作。"""
    if all(values.get(key) is None for key in ("gmv", "ad_spend")):
        raise ValidationError("请填写区间成交金额或投放消耗。")
    reading = capture(session, start, end, origin, values["source_reference"], actor_id,
                      gmv=values.get("gmv"), ad_spend=values.get("ad_spend"))
    return record_session_metric(session_id=session.pk, interval_start_at=start, interval_end_at=end,
                                 end_capture_id=reading.pk, supersedes_id=prior.pk if prior else None,
                                 correction_reason=values.get("correction_reason"), actor_id=actor_id)


@transaction.atomic
def register_attribution(participant, metric, values, origin, actor_id, *, prior=None, keep_gsv_source=False):
    """按本人区间原单登记 GMV、GSV 和消耗，分别保存已知读数。"""
    gmv, gsv, spend = values.get("personal_gmv"), values.get("personal_gsv"), values.get("personal_ad_spend")
    note = values["source_reference"]
    if all(value is None for value in (gmv, gsv, spend)) or not isinstance(note, str) or not note.strip():
        raise ValidationError("请填写个人归因读数及其来源。")
    reading_id = prior.gsv_source_capture_id if prior and keep_gsv_source else None
    if gsv is not None and reading_id is None:
        reading = capture(participant.session, metric.interval_start_at, metric.interval_end_at,
                          origin, note, actor_id, participant=participant, gsv=gsv)
        reading_id = reading.pk
    return record_performance_attribution(
        live_participant_id=participant.pk, session_metric_id=metric.pk, attribution_method_code="MANUAL",
        gsv_source_capture_id=reading_id, attributed_gmv=gmv, attributed_ad_spend=spend, attribution_note=note,
        supersedes_id=prior.pk if prior else None, correction_reason=values.get("correction_reason"), actor_id=actor_id,
    )
