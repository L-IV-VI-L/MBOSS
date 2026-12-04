"""从当前实播参与段逐段核实指定直播间角色的个人月度 GSV 与消耗。"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db.models import Exists, F, OuterRef, Q, Subquery, Sum

from apps.hr.models import Employment
from apps.pm.models import ConfirmationStatus, LiveParticipant, PerformanceAttribution
from apps.hr.performance_input_models import PerformanceInputSource
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.pm.services.metrics import with_current_performance_attribution
from apps.pm.services import duty_gsv
from apps.pm.models import DutyReview
from kit.money import div


def _other_employment(employment_id):
    return Employment.objects.filter(employee_id=OuterRef("employee_id"), hired_on__lte=OuterRef("session__business_date"),
                                     status_code=ConfirmationStatus.CONFIRMED).exclude(pk=employment_id).filter(
        Q(left_on__isnull=True) | Q(left_on__gte=OuterRef("session__business_date")),
    )


def changed_monthly_roi_sources(sources):
    """工资采用与导出前，查出整月个人指标新增归因或遗漏实际参与时间的输入。"""
    facts = with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=OuterRef("employee_id"), role_code=OuterRef("member_plan__role_code"),
        session__project_room_id=OuterRef("member_plan__project_room_id"),
        session__business_date__gte=OuterRef("business_period_start"),
        session__business_date__lt=OuterRef("business_period_end"),
    ))
    # 每条经营区间只计时一次。只采用消耗的自定义方案以消耗行核对。
    personal_gsv_lines = PerformanceInputSource.objects.filter(metric_code="personal_gsv")
    lines = PerformanceInputSource.objects.filter(
        Q(metric_code="personal_gsv") | (
            Q(metric_code="personal_ad_spend") &
            ~Exists(personal_gsv_lines.filter(performance_input_id=OuterRef("performance_input_id")))
        )
    )
    accounted = lines.filter(performance_input_id=OuterRef(OuterRef("pk")), attribution__live_participant_id=OuterRef("pk"))
    durations = accounted.values("performance_input_id").annotate(total=Sum("attribution__session_metric__duration_seconds"))
    duty_used = lines.filter(performance_input_id=OuterRef(OuterRef("pk")), duty_decision__review__participant_id=OuterRef("pk"))
    missing_time = facts.annotate(accounted_seconds=Subquery(durations.values("total")[:1])).filter(
        (~Exists(duty_used) & (Q(accounted_seconds__isnull=True) | ~Q(accounted_seconds=F("duration_seconds"))))
        | Exists(_other_employment(OuterRef(OuterRef("employment_id")))),
    )
    # 同时检测已占满时长后再补登的另一条归因。即使重叠，也必须由经办人复核。
    scoped = PerformanceAttribution.objects.filter(
        live_participant__employee_id=OuterRef("employee_id"), live_participant__role_code=OuterRef("member_plan__role_code"),
        live_participant__session__project_room_id=OuterRef("member_plan__project_room_id"),
        live_participant__session__business_date__gte=OuterRef("business_period_start"),
        live_participant__session__business_date__lt=OuterRef("business_period_end"),
    )
    already_used = lines.filter(performance_input_id=OuterRef(OuterRef("pk")), attribution_id=OuterRef("pk"))
    duty_instead = lines.filter(performance_input_id=OuterRef(OuterRef("pk")),
                                duty_decision__review__participant_id=OuterRef("live_participant_id"))
    extra = with_current_performance_attribution(scoped).filter(~Exists(already_used), ~Exists(duty_instead))
    return (
        Q(status_code__in=("DRAFT", "CONFIRMED"), member_plan__scope_code="ROOM", business_period_start__day=1, business_period_end__day=1,
          business_period_end__lte=F("business_period_start") + timedelta(days=31))
        & (
            (Exists(sources.filter(metric_code="personal_gsv")) & Exists(sources.filter(metric_code="personal_ad_spend")))
            | Exists(sources.filter(duty_decision_id__isnull=False))
            | (Q(plan_version__projectcommissionrule__isnull=False) &
               Exists(sources.filter(metric_code__in=("personal_gsv", "personal_ad_spend"))))
        )
        & (Exists(missing_time) | Exists(extra)
           | Exists(sources.filter(metric_code="personal_ad_spend", attribution__session_metric__ad_spend__isnull=True)))
    )


def personal_gsv(row):
    """个人 GSV 只能取同一参与人、同一经营区间的已确认原读数。"""
    source, metric = row.gsv_source_capture, row.session_metric
    if source is None or source.status_code != ConfirmationStatus.CONFIRMED or source.gsv != row.attributed_gsv or (
        source.live_participant_id != row.live_participant_id or source.session_id != metric.session_id
        or source.scope_code != "PARTICIPANT" or source.reading_kind_code != "INTERVAL"
        or (source.coverage_start_at, source.coverage_end_at) != (metric.interval_start_at, metric.interval_end_at)
    ):
        return None
    return row.attributed_gsv


def uses_duty_gsv(definitions):
    """本人 GSV 可与实播时薪及项目指标合算。需要区间消耗的 ROI 仍逐区间核对。"""
    return "personal_gsv" in definitions and not {"personal_ad_spend", "personal_month_roi", "personal_gmv",
                                                   "session_interval_roi"}.intersection(definitions)


def room_roi_coverage(employee_id, room_id, role_code, start, end, selected_ids, employment_id, *, use_duty=False):
    """以业务日锁定实播范围，分别核对物理版本、连续覆盖与归因读数。"""
    facts = with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=employee_id, role_code=role_code, session__project_room_id=room_id,
        session__business_date__gte=start, session__business_date__lt=end,
    )).annotate(ambiguous_employment=Exists(_other_employment(employment_id))).select_related("session").order_by(
        "session__business_date", "joined_at", "pk",
    )
    participants = list(facts)
    # 对已采用右栏读数的实际参与段以部门经理核定额为唯一来源。
    # 无交接记录的历史段继续使用已确认个人归因；不同人的同时段彼此独立。
    duty_ids = set()
    if use_duty:
        duty_ids = set(DutyReview.objects.filter(participant_id__in=[p.pk for p in participants],
                       start_version__metric=duty_gsv.METRIC, end_version__metric=duty_gsv.METRIC)
                       .values_list("participant_id", flat=True))
    if duty_ids:
        adopted = {d.review.participant_id: d for d in duty_gsv.confirmed().filter(
            review__participant_id__in=duty_ids).select_related("review").order_by("pk")}
        original = [p for p in participants if p.pk not in duty_ids]
        result = interval_coverage(original, selected_ids) if original else evaluate_participant_coverage([], {}, selected_ids)
        if not original:
            result["issues"] = [i for i in result["issues"] if i["code"] != "NO_PARTICIPANTS"]
            result["personal_gsv"] = "0"
        decisions = []
        for p in participants:
            if p.pk not in duty_ids:
                continue
            d = adopted.get(p.pk)
            result["participants"].append({"participant_id": p.pk, "member_id": p.member_id, "session_id": p.session_id,
                                           "attribution_ids": [], "duty_decision_id": d.pk if d else None})
            if p.ambiguous_employment or not d:
                result["issues"].append({"code": "DUTY_PENDING", "message": "个人 GSV 待部门经理确认或任用归属待核。",
                                         "participant_id": p.pk, "attribution_id": None})
                result["personal_gsv"] = None
            else:
                decisions.append({"id": d.pk, "participant_id": p.pk, "amount": format(d.amount, "f")})
        result["duty_gsv"] = decisions
        result["duty_participant_ids"] = sorted(duty_ids)
        if result["personal_gsv"] is not None:
            with localcontext() as ctx:
                ctx.prec = 40
                result["personal_gsv"] = format(sum((Decimal(d["amount"]) for d in decisions),
                                                    Decimal(result["personal_gsv"])), "f")
        result.update(status="INCOMPLETE" if result["issues"] else "COMPLETE", personal_ad_spend=None, roi=None)
        return result
    return interval_coverage(participants, selected_ids)


def interval_coverage(participants, selected_ids):
    """按既有经营区间来源核对未使用交接记录的参与段。"""
    rows = coverage_attributions(PerformanceAttribution.objects.filter(live_participant_id__in=[p.pk for p in participants]))
    by_participant = defaultdict(list)
    for row in rows:
        by_participant[row.live_participant_id].append(row)
    return evaluate_participant_coverage(participants, by_participant, selected_ids)


def coverage_attributions(query):
    """保留各参与段最新确认归因及其有效性，供计薪核对和只读业绩查询共用。"""
    confirmed = PerformanceAttribution.objects.filter(status_code=ConfirmationStatus.CONFIRMED)
    newer = confirmed.filter(live_participant_id=OuterRef("live_participant_id"), metric_key=OuterRef("metric_key"),
                             revision_no__gt=OuterRef("revision_no"))
    usable = with_current_performance_attribution(PerformanceAttribution.objects.filter(pk=OuterRef("pk")))
    return query.filter(status_code=ConfirmationStatus.CONFIRMED).filter(~Exists(newer)).annotate(
        current=Exists(usable),
    ).select_related("session_metric", "gsv_source_capture").order_by(
        "live_participant_id", "session_metric__interval_start_at", "pk",
    )


def evaluate_participant_coverage(participants, by_participant, selected_ids=None):
    """逐段验证当前来源、成员身份、首尾衔接及 GSV 原读数，对缺项单独标明。"""
    selected = None if selected_ids is None else set(selected_ids)
    issues, details, expected, gsv_values, spend_values = [], [], set(), [], []

    def issue(code, message, participant_id=None, attribution_id=None):
        issues.append({"code": code, "message": message, "participant_id": participant_id, "attribution_id": attribution_id})

    if not participants:
        issue("NO_PARTICIPANTS", "没有该任用、房间及角色的已确认实播参与段。")
    for participant in participants:
        if participant.ambiguous_employment:
            issue("EMPLOYMENT_AMBIGUOUS", "该参与段的业务日存在其他已确认任用，请先核对归属。", participant.pk)
        cursor = participant.joined_at
        participant_rows = by_participant[participant.pk]
        detail = {
            "participant_id": participant.pk, "participant_revision": participant.revision_no, "member_id": participant.member_id,
            "session_id": participant.session_id, "session_revision": participant.session.revision_no,
            "business_date": participant.session.business_date, "joined_at": participant.joined_at,
            "left_at": participant.left_at, "attribution_ids": [], "attributions": [],
        }
        details.append(detail)
        if not participant_rows:
            issue("MISSING_ATTRIBUTION", "该实播参与段尚无确认归因。", participant.pk)
            continue
        for row in participant_rows:
            metric, row_id = row.session_metric, row.pk
            detail["attributions"].append({
                "attribution_id": row_id, "revision_no": row.revision_no, "session_metric_id": metric.pk,
                "interval_start_at": metric.interval_start_at, "interval_end_at": metric.interval_end_at,
                "gsv_source_capture_id": row.gsv_source_capture_id, "baseline_capture_id": metric.baseline_capture_id,
                "end_capture_id": metric.end_capture_id, "current": row.current,
            })
            if not row.current:
                issue("STALE_SOURCE", "归因依赖的实播或经营读数已更正，请复核并确认新版本。", participant.pk, row_id)
                continue
            expected.add(row_id)
            detail["attribution_ids"].append(row_id)
            if selected is not None and row_id not in selected:
                issue("OMITTED_ATTRIBUTION", "该段当前确认的归因尚未选用。", participant.pk, row_id)
            if (metric.interval_start_at != cursor or participant.left_at is None
                or not participant.joined_at <= metric.interval_start_at < metric.interval_end_at <= participant.left_at
                or metric.session_id != participant.session_id or row.metric_key != metric.metric_key
                or row.member_id is None or row.member_id != participant.member_id):
                issue("INTERVAL_MISMATCH", "经营区间有空档、重叠或与实际参与段不符。", participant.pk, row_id)
            cursor = metric.interval_end_at
            gsv = personal_gsv(row)
            if gsv is None:
                issue("MISSING_GSV", "缺少同一实播区间的个人 GSV 来源。", participant.pk, row_id)
            else:
                gsv_values.append(gsv)
            if row.attributed_ad_spend is None or metric.ad_spend is None:
                issue("MISSING_SPEND", "缺少个人消耗或可复核的区间消耗。", participant.pk, row_id)
            else:
                spend_values.append(row.attributed_ad_spend)
        if detail["attribution_ids"] and cursor != participant.left_at:
            issue("UNCOVERED_END", "归因未覆盖至该参与段的实际结束时刻。", participant.pk)
    for row_id in sorted((selected or set()) - expected):
        issue("UNEXPECTED_ATTRIBUTION", "所选归因已过期或不在本月房间与角色范围内。", attribution_id=row_id)

    gsv = spend = roi = None
    # 选段齐全后，两种金额分别保留已核实的合计。一项缺数只使对应合计和比值留空。
    codes = {entry["code"] for entry in issues}
    if not codes - {"MISSING_GSV", "MISSING_SPEND"}:
        with localcontext() as context:
            context.prec = 40
            gsv = None if "MISSING_GSV" in codes else sum(gsv_values, Decimal(0))
            spend = None if "MISSING_SPEND" in codes else sum(spend_values, Decimal(0))
            try:
                for amount in (gsv, spend):
                    if amount is not None:
                        DecimalValidator(22, 6)(amount)
            except ValidationError:
                issue("TOTAL_OUT_OF_RANGE", "个人归因合计超出可采用金额范围。")
                gsv = spend = None
            if spend and gsv is not None:
                roi = div(gsv, spend, quantize=False)
    return {
        "status": "INCOMPLETE" if issues else ("ZERO_SPEND" if not spend else "COMPLETE"),
        "expected_attribution_ids": sorted(expected), "issues": issues, "participants": details,
        "personal_gsv": format(gsv, "f") if gsv is not None else None,
        "personal_ad_spend": format(spend, "f") if spend is not None else None,
        "roi": format(roi, "f") if roi is not None else None,
    }
