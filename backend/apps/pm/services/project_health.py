"""从项目属性的实际生效版本读取健康度及变化。"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from apps.pm.models import Project, ProjectVersion
from apps.pm.services.operations import _validate_times


PAGE_SIZE = 20


def _version(row):
    return {
        "id": row.pk, "revision_no": row.revision_no, "health_code": row.health_code,
        "project_status_code": row.project_status_code, "change_reason": row.change_reason,
        "effective_from_at": timezone.localtime(row.effective_from_at).isoformat(),
        "effective_to_at": timezone.localtime(row.effective_to_at).isoformat() if row.effective_to_at else None,
        "recorded_at": timezone.localtime(row.recorded_at).isoformat(),
    }


def _as_of(project, versions, instant):
    candidates = list(versions.filter(effective_from_at__lte=instant).filter(
        Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=instant),
    ).order_by("-effective_from_at", "-revision_no")[:2])
    if len(candidates) > 1:
        return "HISTORY_AMBIGUOUS", None
    if candidates:
        row = candidates[0]
        return ("UNMARKED" if row.health_code is None else "RECORDED"), _version(row)
    if timezone.localdate(instant) < project.starts_on:
        return "BEFORE_PROJECT", None
    return "HISTORY_MISSING", None


def _transitions(versions):
    preceding = ProjectVersion.timeline.filter(project_id=OuterRef("project_id")).filter(
        Q(effective_from_at__lt=OuterRef("effective_from_at"))
        | Q(effective_from_at=OuterRef("effective_from_at"), revision_no__lt=OuterRef("revision_no")),
    ).order_by("-effective_from_at", "-revision_no")
    rows = versions.annotate(
        previous_id=Subquery(preceding.values("pk")[:1]),
        previous_health_code=Subquery(preceding.values("health_code")[:1]),
        previous_end=Subquery(preceding.values("effective_to_at")[:1]),
    )
    # 同色属性更新不构成健康变化；只有紧接的上一版才能比较前后状态。
    changed = (
        Q(health_code__isnull=True, previous_health_code__isnull=False)
        | Q(health_code__isnull=False, previous_health_code__isnull=True)
        | (Q(health_code__isnull=False, previous_health_code__isnull=False) & ~Q(health_code=F("previous_health_code")))
    )
    discontinuous = Q(previous_end__isnull=True) | ~Q(previous_end=F("effective_from_at"))
    return rows.filter(
        Q(previous_id__isnull=True, health_code__isnull=False)
        | (Q(previous_id__isnull=False) & (Q(previous_end=F("effective_from_at")) & changed
                                         | discontinuous & Q(health_code__isnull=False))),
    )


def get_project_health_history(*, project_id, as_of=None, page=1):
    """精确查询指定业务时刻，并分页返回已记录的健康度变化。"""
    instant = timezone.now() if as_of is None else as_of
    _validate_times(instant, None, "as_of")
    if type(page) is not int or not 1 <= page <= 2**31 - 1:
        raise ValidationError("请选择有效页码。")
    project = Project.objects.only("starts_on").filter(pk=project_id).first()
    if project is None:
        return None
    versions = ProjectVersion.timeline.filter(project=project)
    as_of_status, as_of_version = _as_of(project, versions, instant)
    rows = _transitions(versions)
    total = rows.count()
    start = (page - 1) * PAGE_SIZE
    selected = rows.order_by("-effective_from_at", "-revision_no")[start:start + PAGE_SIZE] if start < total else []
    items = []
    for row in selected:
        contiguous = row.previous_id is not None and row.previous_end == row.effective_from_at
        change = "INITIAL" if row.previous_id is None else "CHANGED" if contiguous else "GAP"
        items.append({**_version(row), "previous_health_code": row.previous_health_code if contiguous else None, "change_code": change})
    return {
        "project_id": project_id, "as_of": timezone.localtime(instant).isoformat(),
        "as_of_status": as_of_status, "as_of_version": as_of_version,
        "items": items, "total_count": total, "page": page, "page_size": PAGE_SIZE,
    }
