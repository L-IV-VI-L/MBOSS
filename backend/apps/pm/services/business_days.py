"""确认、撤销和复核品牌业务日的无实播事实。"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.pm.models import BusinessDayReview, ConfirmationStatus, LiveSession, MonthlyMetric
from apps.pm.services.live_fact_versions import with_current_live_sessions
from apps.pm.services.operations import _project_lock, _required_text


DECISION = BusinessDayReview.Decision
INITIAL_PENDING = Q(revision_no=1, status_code__in=(ConfirmationStatus.DRAFT, ConfirmationStatus.INCOMPLETE))


class LiveActivityConflict(ValidationError):
    """当前品牌业务日已有登记或待归日的实播。"""


def _validate_date(day):
    if type(day) is not date:
        raise ValidationError({"business_date": "请选择具体业务日。"})


def _session_scope(first, last):
    """已选业务日优先，未归日的实播按本地时段保守阻断。"""
    zone = timezone.get_default_timezone()
    start = datetime.combine(first, time.min, tzinfo=zone)
    end = datetime.combine(last, time.max, tzinfo=zone)
    return Q(business_date__range=(first, last)) | (
        Q(business_date__isnull=True, actual_start_at__lte=end)
        & (Q(actual_end_at__isnull=True) | Q(actual_end_at__gt=start))
    )


def active_live_sessions(queryset):
    """保留当前确认头和初次登记待核的场次，排除更正草稿及历史确认版。"""
    confirmed = with_current_live_sessions(LiveSession.objects.filter(pk=OuterRef("pk")))
    return queryset.filter(INITIAL_PENDING | Exists(confirmed))


def scoped_live_sessions(project, first, last):
    """查询品牌所选业务日内的当前实播事实，待归日按实际时段纳入。"""
    return active_live_sessions(LiveSession.objects.filter(_session_scope(first, last), project_room__project=project))


def _unassigned_day_range(session):
    zone = timezone.get_default_timezone()
    start = timezone.localdate(session.actual_start_at, zone)
    end = timezone.localtime(session.actual_end_at, zone) if session.actual_end_at else None
    # 结束时刻是开区间。恰在午夜结束时不会占用结束当天。
    return start, end


def unassigned_sessions_by_day(sessions, first, last):
    """在月度窗口内按实际时段列出可能影响各日的未归日场次。"""
    result = defaultdict(list)
    zone = timezone.get_default_timezone()
    for session in sessions:
        start, end = _unassigned_day_range(session)
        first_candidate = max(first, start)
        for offset in range((last - first_candidate).days + 1):
            day = first_candidate + timedelta(days=offset)
            if end is not None and datetime.combine(day, time.min, tzinfo=zone) >= end:
                break
            result[day].append(session.pk)
    return result


def latest_business_day_reviews(project, first, last):
    """按有效窗口读取每个业务日最新的确认、撤销或已失效版本。"""
    return project.business_day_reviews.filter(business_date__range=(first, last), successor__isnull=True)


def _current_blockers(project, day):
    return list(scoped_live_sessions(project, day, day).order_by("pk").values_list("pk", flat=True))


def business_day_review_snapshot(review, blocking_session_ids, *, is_latest=True):
    """序列化结论及其历史失效证据，保留当前阻断场次供业务复核。"""
    status = "SUPERSEDED"
    if is_latest:
        if review.decision_code == DECISION.REVOKED:
            status = "REVOKED"
        elif review.invalidated_at or blocking_session_ids:
            status = "STALE"
        else:
            status = "CONFIRMED"
    zone = timezone.get_default_timezone()
    return {
        "id": review.pk, "project_id": review.project_id, "business_date": review.business_date.isoformat(),
        "revision_no": review.revision_no, "decision_code": review.decision_code, "basis": review.basis,
        "supersedes_id": review.supersedes_id, "status_code": status, "blocking_session_ids": blocking_session_ids,
        "reviewed_at": timezone.localtime(review.created_at, zone).isoformat(),
        "invalidated_at": timezone.localtime(review.invalidated_at, zone).isoformat() if review.invalidated_at else None,
        "invalidated_by_session_id": review.invalidated_by_session_id,
    }


@transaction.atomic
def get_business_day_reviews(*, project_id, business_date):
    """读取日期完整修订链，即使日期后来离开项目有效范围也能追溯。"""
    _validate_date(business_date)
    project = _project_lock(project_id)
    blockers = _current_blockers(project, business_date)
    rows = project.business_day_reviews.filter(business_date=business_date).order_by("-revision_no")
    return [business_day_review_snapshot(row, blockers, is_latest=index == 0) for index, row in enumerate(rows)]


@transaction.atomic
def record_business_day_review(*, project_id, business_date, decision_code, basis, request_key, supersedes_id=None,
                               actor_id=None):
    """在项目锁内追加复核版本，拦截仍有实播的无实播确认。"""
    _validate_date(business_date)
    if decision_code not in DECISION.values:
        raise ValidationError({"decision_code": "请选择确认无实播或撤销确认。"})
    if supersedes_id is not None and (type(supersedes_id) is not int or supersedes_id < 1):
        raise ValidationError({"supersedes_id": "请选择有效的日结论版本。"})
    basis = _required_text(basis, "basis", 4000)
    key = _required_text(request_key, "request_key", 64)
    project = _project_lock(project_id)
    existing = project.business_day_reviews.filter(request_key=key).first()
    blockers = _current_blockers(project, business_date)
    if existing is not None:
        if (existing.business_date, existing.decision_code, existing.basis, existing.supersedes_id) != (
            business_date, decision_code, basis, supersedes_id,
        ):
            raise ValidationError({"request_key": "该业务日复核请求已保存，内容已有变化。"})
        return business_day_review_snapshot(existing, blockers, is_latest=not hasattr(existing, "successor"))

    latest = project.business_day_reviews.filter(business_date=business_date).order_by("-revision_no").first()
    if supersedes_id != (latest.pk if latest else None):
        raise ValidationError({"supersedes_id": "请先读取该业务日的当前版本再更正。"})
    if decision_code == DECISION.REVOKED:
        if latest is None or latest.decision_code != DECISION.NO_LIVE:
            raise ValidationError({"supersedes_id": "请选择当前的无实播确认后撤销。"})
    else:
        if (business_date < project.starts_on or (project.ends_on is not None and business_date > project.ends_on)
                or business_date > timezone.localdate(timezone=timezone.get_default_timezone())):
            raise ValidationError({"business_date": "无实播确认须属于品牌有效期间且业务日已到。"})
        if blockers:
            raise LiveActivityConflict({"business_date": "该业务日已有登记或待归日的实播，请先核对场次。"})
    row = project.business_day_reviews.create(
        business_date=business_date, decision_code=decision_code, basis=basis, request_key=key,
        revision_no=latest.revision_no + 1 if latest else 1, supersedes=latest,
        created_by_id=actor_id, updated_by_id=actor_id,
    )
    if latest is not None and latest.decision_code == DECISION.NO_LIVE:
        _invalidate_dependent_monthly_rollups(project.pk, [(latest.pk, business_date)], row.created_at)
    return business_day_review_snapshot(row, blockers)


def invalidate_no_live_reviews(session):
    """由实播写入在项目锁内调用，保存首次使结论失效的场次。"""
    project_id = session.project_room.project_id
    reviews = BusinessDayReview.objects.filter(
        project_id=project_id, decision_code=DECISION.NO_LIVE,
        invalidated_at__isnull=True, successor__isnull=True,
    )
    if session.business_date is not None:
        reviews = reviews.filter(business_date=session.business_date)
    else:
        first, end = _unassigned_day_range(session)
        reviews = reviews.filter(business_date__gte=first)
        if end is not None:
            # 午夜结束只覆盖之前的日期，其余情况覆盖结束所在日的一部分。
            lookup = "business_date__lt" if end.time() == time.min else "business_date__lte"
            reviews = reviews.filter(**{lookup: end.date()})
    versions = list(reviews.values_list("pk", "business_date"))
    if not versions:
        return
    now = timezone.now()
    BusinessDayReview.objects.filter(pk__in=[pk for pk, _ in versions]).update(
        invalidated_at=now, invalidated_by_session=session, updated_at=now, updated_by_id=session.updated_by_id,
    )
    _invalidate_dependent_monthly_rollups(project_id, versions, now)


def _adopted_no_live_proofs(monthly_rollup):
    days = monthly_rollup.input_manifest.get("rollup", {}).get("days", [])
    proofs = (day.get("no_live_review") for day in days)
    return [proof for proof in proofs if proof and proof.get("status_code") == "CONFIRMED"]


def _invalidate_dependent_monthly_rollups(project_id, versions, invalidated_at):
    """在项目锁内只标记确切采用日结论版本的月报，保留原清单与确认状态。"""
    from apps.pm.services.operating_rollups import LIVE_SOURCES

    proofs_by_month = defaultdict(set)
    for review_id, day in versions:
        proofs_by_month[day.replace(day=1)].add(review_id)
    rows = MonthlyMetric.objects.filter(
        project_id=project_id, period_month__in=proofs_by_month, source_system_code__in=LIVE_SOURCES,
        no_live_invalidated_at__isnull=True,
    )
    affected = [
        row.pk for row in rows.only("id", "period_month", "input_manifest")
        if any(proof["id"] in proofs_by_month[row.period_month] for proof in _adopted_no_live_proofs(row))
    ]
    rows.filter(pk__in=affected).update(no_live_invalidated_at=invalidated_at)


def stale_no_live_dates(rows):
    """指出月报原采用的业务日结论中需要复核的日期。"""
    proofs = {row.pk: _adopted_no_live_proofs(row) for row in rows}
    proof_ids = {proof["id"] for adopted in proofs.values() for proof in adopted}
    current = set(BusinessDayReview.objects.filter(pk__in=proof_ids, invalidated_at__isnull=True, successor__isnull=True)
                  .values_list("pk", flat=True))
    return {
        pk: [proof["business_date"] for proof in adopted if proof["id"] not in current]
        for pk, adopted in proofs.items()
    }
