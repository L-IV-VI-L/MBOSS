"""定位一个实播场次或参与段已被哪些确切的记录引用。"""

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Window

from apps.hr.attendance_models import AttendanceEvidence, AttendanceMonth
from apps.hr.payroll_models import PayrollLine, PayrollRecord
from apps.hr.performance_input_models import PerformanceInput, PerformanceInputSource
from apps.hr.performance_result_models import PerformanceItem, PerformanceItemSource
from apps.pm.models import (
    ConfirmationStatus, LiveParticipant, LiveSession, MetricCapture, MonthlyMetric, PerformanceAttribution, SessionMetric,
)
from apps.pm.services.operating_rollups import LEGACY_ROLLUP_METHOD, ROLLUP_METHOD, LIVE_SOURCES, SOURCE_SYSTEM
from apps.pm.violations_models import Violation, ViolationParty


REFERENCE_LIMIT = 50
MONTHLY_READ_SIZE = 16


class LiveReferenceNotFound(LookupError):
    """指定场次或参与段不在所选范围内。"""


def _linked_id(rows, field):
    return Subquery(rows.order_by("pk").values(field)[:1])


def _group(kind, label, rows, source_fields, *, direct=False, dated=False, label_field=None):
    rows = rows.annotate(_total_count=Window(Count("pk")))
    if isinstance(direct, Q):
        rows = rows.annotate(_direct_match=direct, _direct_count=Window(Count("pk", filter=direct)))
        relation_fields = ("_direct_match", "_direct_count")
    else:
        relation_fields = ()
    period_fields = ("period_month",) if dated else ()
    label_fields = (label_field,) if label_field else ()
    entries = list(rows.order_by("-pk").values(
        "pk", "status_code", "_total_count", "revision_no", *relation_fields, *period_fields, *label_fields, *source_fields,
    )[:REFERENCE_LIMIT])
    total = entries[0]["_total_count"] if entries else 0
    if isinstance(direct, Q):
        direct_count = entries[0]["_direct_count"] if entries else 0
    else:
        direct_count = total if direct else 0

    items = []
    for row in entries:
        period = row.get("period_month")
        items.append({
            "id": row["pk"],
            "label": row.get(label_field) or label,
            "status_code": row["status_code"],
            "revision_no": row["revision_no"],
            "period_month": period.isoformat() if period else None,
            "relation": "DIRECT" if row.get("_direct_match", direct) else "TRACEABLE",
            "source_ids": {field: row[field] for field in source_fields if row[field] is not None},
        })
    return {"kind": kind, "total_count": total, "direct_count": direct_count,
            "traceable_count": total - direct_count, "items": items}


def _adopted_intervals(manifest, session):
    if manifest.get("origin") != SOURCE_SYSTEM or manifest.get("method") not in (LEGACY_ROLLUP_METHOD, ROLLUP_METHOD):
        return []
    rollup = manifest.get("rollup", {})
    if rollup.get("is_ready") is not True:
        return []
    business_day = session.business_date.isoformat()
    for day in rollup.get("days", []):
        if day.get("business_date") != business_day:
            continue
        for line in day.get("sessions", []):
            if line.get("session_id") == session.pk and line.get("issues") == []:
                return [interval["id"] for interval in line["intervals"]]
    return []


def _monthly_rollups(project_id, session):
    """以场次自己的业务月缩小索引查询，再匹配实际采用的物理行。"""
    items = []
    total = 0
    if session.business_date is not None:
        month = session.business_date.replace(day=1)
        rows = MonthlyMetric.objects.filter(
            project_id=project_id, period_month=month, source_system_code__in=LIVE_SOURCES,
            status_code=ConfirmationStatus.CONFIRMED,
        ).order_by("-revision_no").values("id", "revision_no", "input_manifest")
        remaining = rows
        # 键集分批限制每次读取量，避免数据库驱动缓冲整月所有历史清单。
        while batch := list(remaining[:MONTHLY_READ_SIZE]):
            for row in batch:
                intervals = _adopted_intervals(row["input_manifest"], session)
                if not intervals:
                    continue
                total += 1
                if len(items) < REFERENCE_LIMIT:
                    items.append({
                        "id": row["id"], "label": "品牌月度经营", "status_code": ConfirmationStatus.CONFIRMED,
                        "revision_no": row["revision_no"], "period_month": month.isoformat(), "relation": "TRACEABLE",
                        "source_ids": {"session_id": session.pk}, "interval_ids": intervals[:REFERENCE_LIMIT],
                        "interval_count": len(intervals),
                    })
            if len(batch) < MONTHLY_READ_SIZE:
                break
            remaining = rows.filter(revision_no__lt=batch[-1]["revision_no"])
    return {"kind": "MONTHLY_METRIC", "total_count": total, "direct_count": 0, "traceable_count": total, "items": items}


def review_live_references(*, project_id, session_id, participant_id=None):
    """沿明确的外键及确认快照核对历史引用。"""
    session = LiveSession.objects.filter(pk=session_id, project_room__project_id=project_id).only("business_date").first()
    if session is None:
        raise LiveReferenceNotFound("所选品牌没有此实播场次。")

    participants = LiveParticipant.objects.filter(session_id=session_id)
    participant_scope = participant_id is not None
    if participant_scope:
        participants = participants.filter(pk=participant_id)
        if not participants.exists():
            raise LiveReferenceNotFound("该参与段不属于所选场次。")

    participant_ids = participants.values("pk")
    captures = MetricCapture.objects.filter(project_id=project_id, session_id=session_id)
    metrics = SessionMetric.objects.filter(session_id=session_id)
    if participant_scope:
        captures = captures.filter(live_participant_id=participant_id)
        metrics = metrics.none()
    attributions = PerformanceAttribution.objects.filter(live_participant_id__in=participant_ids)
    attribution_ids = attributions.values("pk")

    attendance_evidence = AttendanceEvidence.objects.filter(live_participant_id__in=participant_ids)
    adopted_attendance = attendance_evidence.filter(attendance_month_id=OuterRef("pk"))
    attendance = AttendanceMonth.objects.filter(Exists(adopted_attendance)).annotate(
        matched_evidence_id=_linked_id(adopted_attendance, "pk"),
    )

    input_attribution = PerformanceInputSource.objects.filter(
        attribution_id__in=attribution_ids, performance_input_id=OuterRef("pk"),
    )
    inputs = PerformanceInput.objects.filter(Exists(input_attribution)).annotate(
        matched_attribution_id=_linked_id(input_attribution, "attribution_id"),
    )
    item_attribution = PerformanceItemSource.objects.filter(
        attribution_id__in=attribution_ids, performance_item_id=OuterRef("pk"),
    )
    results = PerformanceItem.objects.filter(
        Q(performance_input_id__in=inputs.values("pk")) | Q(Exists(item_attribution)),
    ).annotate(matched_attribution_id=_linked_id(item_attribution, "attribution_id"))

    adopted_performance = PayrollLine.objects.filter(
        performance_item_id__in=results.values("pk"), payroll_record_id=OuterRef("pk"),
    )
    payroll_attendance = attendance.filter(pk=OuterRef("attendance_month_id"))
    payroll = PayrollRecord.objects.filter(Exists(payroll_attendance) | Exists(adopted_performance)).annotate(
        matched_attendance_id=_linked_id(payroll_attendance, "pk"),
        matched_performance_item_id=_linked_id(adopted_performance, "performance_item_id"),
        revision_no=F("batch__revision_no"), period_month=F("batch__period_month"),
    )

    violations = Violation.objects.filter(project_id=project_id, session_id=session_id)
    if participant_scope:
        violations = violations.none()
    party_scope = Q(live_participant_id__in=participant_ids)
    if not participant_scope:
        party_scope |= Q(violation__session_id=session_id)
    violation_parties = ViolationParty.objects.filter(party_scope, violation__project_id=project_id)

    return {
        "scope_code": "PARTICIPANT" if participant_scope else "SESSION",
        "project_id": project_id, "session_id": session_id, "participant_id": participant_id,
        "groups": [
            _group("METRIC_CAPTURE", "经营读数", captures, ("session_id", "live_participant_id"),
                   direct=True if participant_scope else Q(live_participant_id__isnull=True), label_field="source_record_key"),
            _group("SESSION_METRIC", "经营区间", metrics, ("session_id", "baseline_capture_id", "end_capture_id"),
                   direct=True),
            _group("PERFORMANCE_ATTRIBUTION", "个人归因", attributions,
                   ("live_participant_id", "session_metric_id", "gsv_source_capture_id"), direct=participant_scope),
            _group("ATTENDANCE", "出勤月记录", attendance, ("matched_evidence_id",),
                   direct=participant_scope, dated=True),
            _group("PERFORMANCE_INPUT", "绩效输入", inputs, ("matched_attribution_id",), dated=True),
            _group("PERFORMANCE_RESULT", "绩效结果", results, ("performance_input_id", "matched_attribution_id"),
                   dated=True),
            _group("PAYROLL", "工资记录", payroll, ("matched_attendance_id", "matched_performance_item_id"), dated=True),
            _group("VIOLATION", "违规记录", violations, ("session_id",), direct=True),
            _group("VIOLATION_PARTY", "违规责任记录", violation_parties, ("violation_id", "live_participant_id"),
                   direct=participant_scope),
            *([] if participant_scope else [_monthly_rollups(project_id, session)]),
        ],
    }
