"""按实播业务日查询历史任用、任职及实际个人归因来源。"""

from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from apps.hr.models import Assignment, Employee, Employment, Position, RecordStatus
from apps.org.models import Department
from apps.pm.metrics_models import PerformanceAttribution
from apps.pm.models import ConfirmationStatus, LiveParticipant, Project
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.pm.services.metrics import with_current_performance_attribution
from apps.pm.services.operations import ROOM_ROLE_NAMES


PAGE_SIZE = 20
SOURCE_PAGE_SIZE = 20
OPTION_LIMIT = 30
MAX_PERIOD_DAYS = 93


def _identifier(value, optional=False):
    if value is None and optional:
        return
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValidationError("请选择有效的查询对象。")


def _page_number(value, total, size):
    if type(value) is not int or value < 1:
        raise ValidationError("请选择有效的页码。")
    return min(value, max(1, (total + size - 1) // size))


def _dated_employments():
    return Employment.objects.filter(
        employee_id=OuterRef("employee_id"), status_code=RecordStatus.CONFIRMED, hired_on__lte=OuterRef("session__business_date"),
    ).filter(Q(left_on__isnull=True) | Q(left_on__gte=OuterRef("session__business_date"))).order_by("pk")


def _dated_assignments():
    return Assignment.objects.filter(
        employment_id=OuterRef("history_job_id"), status_code=RecordStatus.CONFIRMED, valid_from__lte=OuterRef("session__business_date"),
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=OuterRef("session__business_date"))).order_by("pk")


def _confirmed_facts():
    return LiveParticipant.objects.filter(
        status_code=ConfirmationStatus.CONFIRMED, session__status_code=ConfirmationStatus.CONFIRMED,
        session__business_date__isnull=False, left_at__isnull=False, duration_seconds__isnull=False,
    )


def with_achievement_history(query):
    """按参播业务日解析任用和任职，并显式标记历史重叠。"""
    # 第二条命中即为歧义，不能按工号、最新任职或下拉筛选强行分配。
    employments = _dated_employments()
    query = query.annotate(
        history_job_id=Subquery(employments.values("pk")[:1]),
        other_job=Subquery(employments.values("pk")[1:2]),
    )
    assignments = _dated_assignments()
    return query.annotate(
        history_assignment_id=Subquery(assignments.values("pk")[:1]),
        other_assignment=Subquery(assignments.values("pk")[1:2]),
    ).select_related("session__project_version", "session__project_room__project", "session__project_room__room", "member", "employee")


def _newest_confirmed_attributions():
    rows = PerformanceAttribution.objects.filter(status_code=ConfirmationStatus.CONFIRMED)
    newer = rows.filter(live_participant_id=OuterRef("live_participant_id"), metric_key=OuterRef("metric_key"),
                        revision_no__gt=OuterRef("revision_no"))
    return rows.filter(~Exists(newer))


def _local(value):
    return timezone.localtime(value, timezone.get_default_timezone()).isoformat() if value is not None else None


def _history_details(row, employments, assignments):
    result = {
        "employment_id": None, "employee_no": None, "assignment_id": None, "department_id": None, "department_name": None,
        "position_id": None, "position_name": None, "employment_type_code": None,
    }
    if row.other_job is not None:
        return {**result, "history_status": "EMPLOYMENT_AMBIGUOUS"}
    job = employments.get(row.history_job_id)
    if job is None:
        return {**result, "history_status": "EMPLOYMENT_MISSING"}
    result.update(employment_id=job.pk, employee_no=job.employee_no)
    if row.other_assignment is not None:
        return {**result, "history_status": "ASSIGNMENT_AMBIGUOUS"}
    assignment = assignments.get(row.history_assignment_id)
    if assignment is None:
        return {**result, "history_status": "ASSIGNMENT_MISSING"}
    result.update(
        assignment_id=assignment.pk, department_id=assignment.department_id, department_name=assignment.department_name_snapshot,
        position_id=assignment.position_id, position_name=assignment.position_name, employment_type_code=assignment.employment_type_code,
    )
    return {**result, "history_status": "RESOLVED" if assignment.position_id else "POSITION_UNLINKED"}


def _participant_item(row, employments, assignments):
    session = row.session
    link = session.project_room
    return {
        "participant_id": row.pk, "participant_revision": row.revision_no,
        "session_id": session.pk, "session_key": session.session_key, "session_revision": session.revision_no,
        "project_id": link.project_id, "project_code": link.project.project_code,
        "project_name": session.project_version.project_name_snapshot, "project_room_id": link.pk, "room_name": link.room.name,
        "business_date": session.business_date, "employee_id": row.employee_id,
        "employee_name": row.employee.full_name, "role_code": row.role_code,
        "role_name": row.member.role_name_snapshot if row.member_id else ROOM_ROLE_NAMES.get(row.role_code, row.role_code),
        "joined_at": _local(row.joined_at), "left_at": _local(row.left_at), "duration_seconds": row.duration_seconds,
        **_history_details(row, employments, assignments),
    }


def _serialize_participants(rows):
    employments = Employment.objects.in_bulk({row.history_job_id for row in rows if row.history_job_id is not None})
    assignments = Assignment.objects.in_bulk({row.history_assignment_id for row in rows if row.history_assignment_id is not None})
    return [_participant_item(row, employments, assignments) for row in rows]


def _gsv_overview(participant_ids):
    # 仅检查当前页的归因。同段多条来源保留原值和出处，不按区间直接求和。
    newest = _newest_confirmed_attributions().filter(live_participant_id__in=participant_ids)
    usable = with_current_performance_attribution(PerformanceAttribution.objects.filter(pk=OuterRef("pk")))
    rows = newest.annotate(usable=Exists(usable)).values_list("live_participant_id", "attributed_gsv", "usable")
    counts = {}
    for participant_id, amount, current in rows.iterator(chunk_size=200):
        known, missing, stale, first = counts.get(participant_id, (0, 0, False, None))
        if not current:
            stale = True
        elif amount is None:
            missing += 1
        else:
            known += 1
            first = amount if known == 1 else None
        counts[participant_id] = (known, missing, stale, first)
    return counts


def _gsv_status(coverage):
    known, missing, stale, first = coverage or (0, 0, False, None)
    if stale:
        return "NEEDS_REVIEW", None
    if known and missing:
        return "INCOMPLETE", None
    if known > 1:
        return "MULTIPLE", None
    if not known:
        return "MISSING", None
    return "CONFIRMED", format(first, "f")


def list_achievement_sources(
    *, start_on, end_on, project_id=None, department_id=None, position_id=None, employee_id=None,
    employment_type_code=None, role_code=None, page=1,
):
    """按业务日列出确认参与段，部门、岗位和用工分类使用同一历史任职。"""
    if type(start_on) is not date or type(end_on) is not date or not 0 <= (end_on - start_on).days < MAX_PERIOD_DAYS:
        raise ValidationError(f"请选择最多 {MAX_PERIOD_DAYS} 天的有效业务日范围。")
    for model, identifier, label in (
        (Project, project_id, "品牌项目"), (Department, department_id, "历史部门"),
        (Position, position_id, "人事岗位"), (Employee, employee_id, "员工"),
    ):
        _identifier(identifier, optional=True)
        if identifier is not None and not model.objects.filter(pk=identifier).exists():
            raise ValidationError(f"请选择存在的{label}。")
    if employment_type_code is not None and employment_type_code not in Assignment.EmploymentType.values:
        raise ValidationError("请选择有效的用工类型。")
    if role_code is not None and (not isinstance(role_code, str) or role_code not in ROOM_ROLE_NAMES):
        raise ValidationError("请选择有效的实播角色。")
    rows = with_current_live_participants(_confirmed_facts().filter(session__business_date__range=(start_on, end_on)))
    scope_filters = {"session__project_room__project_id": project_id, "employee_id": employee_id, "role_code": role_code}
    rows = with_achievement_history(rows.filter(**{key: value for key, value in scope_filters.items() if value is not None}))
    history_filters = {"department_id": department_id, "position_id": position_id, "employment_type_code": employment_type_code}
    history_filters = {key: value for key, value in history_filters.items() if value is not None}
    if history_filters:
        matching = Assignment.objects.filter(pk=OuterRef("history_assignment_id"), **history_filters)
        rows = rows.filter(other_job__isnull=True, other_assignment__isnull=True).filter(Exists(matching))
    total = rows.count()
    page = _page_number(page, total, PAGE_SIZE)
    start = (page - 1) * PAGE_SIZE
    window = list(rows.order_by("-session__business_date", "pk")[start:start + PAGE_SIZE])
    items = _serialize_participants(window)
    coverage = _gsv_overview([row.pk for row in window])
    for item in items:
        item["gsv_status"], item["personal_gsv"] = _gsv_status(coverage.get(item["participant_id"]))
    return {"items": items, "total": total, "page": page, "page_size": PAGE_SIZE}


def list_achievement_options(*, kind, query=""):
    """按业务名称或编码检索可用于历史查询的目录。"""
    if kind == "project":
        rows = Project.objects.filter(Q(name__icontains=query) | Q(project_code__icontains=query)).order_by("name", "pk")
        values = [(row.pk, f"{row.name} · {row.project_code}") for row in rows[:OPTION_LIMIT + 1]]
    elif kind == "position":
        rows = Position.objects.filter(Q(name__icontains=query) | Q(code__icontains=query) | Q(department__name__icontains=query))
        rows = rows.select_related("department").order_by("department__name", "name", "pk")
        values = [(row.pk, f"{row.department.name} · {row.name} · {row.code}") for row in rows[:OPTION_LIMIT + 1]]
    elif kind == "department":
        rows = Department.objects.filter(Q(name__icontains=query) | Q(code__icontains=query)).order_by("name", "pk")
        values = [(row.pk, f"{row.name} · {row.code}") for row in rows[:OPTION_LIMIT + 1]]
    elif kind == "employee":
        jobs = Employment.objects.filter(employee_id=OuterRef("pk"), status_code=RecordStatus.CONFIRMED).order_by("-hired_on", "-pk")
        matching_jobs = jobs.filter(employee_no__icontains=query)
        rows = Employee.objects.filter(Exists(jobs)).filter(Q(full_name__icontains=query) | Exists(matching_jobs))
        # 工号搜索显示匹配的任用号，但选择项仍使用稳定的员工 ID。
        rows = rows.annotate(match_no=Subquery(matching_jobs.values("employee_no")[:1]),
                             latest_no=Subquery(jobs.values("employee_no")[:1])).order_by("full_name", "pk")
        values = [(row.pk, f"{row.full_name} · {row.match_no or row.latest_no}") for row in rows[:OPTION_LIMIT + 1]]
    else:
        raise ValidationError("请选择品牌项目、历史部门、员工或人事岗位目录。")
    return {"items": [{"id": pk, "label": label} for pk, label in values[:OPTION_LIMIT]], "has_more": len(values) > OPTION_LIMIT}


def get_achievement_source_detail(*, participant_id, page=1):
    """按精确参与段读取全部确认归因版本，历史值始终标明采用状态。"""
    _identifier(participant_id)
    facts = _confirmed_facts().filter(pk=participant_id)
    row = with_achievement_history(facts).first()
    if row is None:
        return None
    current = with_current_live_participants(facts).exists()
    records = row.attributions.filter(status_code=ConfirmationStatus.CONFIRMED).order_by("metric_key", "-revision_no", "pk")
    total = records.count()
    page = _page_number(page, total, SOURCE_PAGE_SIZE)
    start = (page - 1) * SOURCE_PAGE_SIZE
    window = list(records.select_related("session_metric", "gsv_source_capture")[start:start + SOURCE_PAGE_SIZE])
    ids = [item.pk for item in window]
    live = set(with_current_performance_attribution(PerformanceAttribution.objects.filter(pk__in=ids)).values_list("pk", flat=True))
    latest = set(_newest_confirmed_attributions().filter(pk__in=ids).values_list("pk", flat=True))
    sources = []
    for item in window:
        capture, metric = item.gsv_source_capture, item.session_metric
        if not current or item.pk not in latest:
            status = "HISTORICAL"
        elif item.pk not in live:
            status = "NEEDS_REVIEW"
        else:
            status = "CONFIRMED" if item.attributed_gsv is not None else "MISSING"
        sources.append({
            "attribution_id": item.pk, "attribution_revision": item.revision_no, "status_code": status,
            "method_name": item.get_attribution_method_code_display(),
            "personal_gsv": format(item.attributed_gsv, "f") if item.attributed_gsv is not None else None,
            "interval_id": metric.pk, "interval_revision": metric.revision_no,
            "interval_start_at": _local(metric.interval_start_at), "interval_end_at": _local(metric.interval_end_at),
            "capture_id": capture.pk if capture else None, "capture_revision": capture.revision_no if capture else None,
            "source_record_key": capture.source_record_key if capture else None,
            "source_version_key": capture.source_version_key if capture else None,
            "source_line_key": capture.source_line_key if capture else None,
        })
    return {
        "participant": _serialize_participants([row])[0], "current": current, "items": sources,
        "page": page, "page_size": SOURCE_PAGE_SIZE, "total": total,
    }
