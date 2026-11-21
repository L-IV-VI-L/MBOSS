"""从项目成员关系读取同一员工的品牌与直播间角色历史。"""

from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.services.employment import _record_id
from apps.pm.models import ConfirmationStatus, Project, ProjectMember
from apps.pm.services.operations import MANAGEMENT_ROLE_NAMES


PAGE_SIZE = 20


def _effective_interval(row):
    """核对项目和房间关联的共同期间，截止统一转换为含当日。"""
    project, room = row.project, row.project_room
    if project.status_code == Project.Status.ENDED and project.ends_on is None:
        return None
    starts = [project.starts_on, row.valid_from]
    ends = [project.ends_on, row.valid_to - timedelta(days=1) if row.valid_to else None]
    if room is not None:
        if room.project_id != row.project_id or room.status_code != ConfirmationStatus.CONFIRMED:
            return None
        starts.append(room.valid_from)
        ends.append(room.valid_to - timedelta(days=1) if room.valid_to else None)
    first = max(starts)
    last = min((end for end in ends if end is not None), default=None)
    return None if last is not None and last < first else (first, last)


def _state(row, as_of):
    if row.status_code == ConfirmationStatus.VOID:
        return "VOID"
    if row.status_code != ConfirmationStatus.CONFIRMED:
        return "UNCONFIRMED"
    interval = _effective_interval(row)
    if interval is None:
        return "SCOPE_UNAVAILABLE"
    first, last = interval
    if as_of < first:
        return "UPCOMING"
    return "ENDED" if last is not None and as_of > last else "ACTIVE"


def _employment_overlap(row, job):
    """只展示关系记录与选中任用的日期交集，任用离职日含当日。"""
    start = max(row.valid_from, job.hired_on)
    end = min((day for day in (job.left_on, row.valid_to - timedelta(days=1) if row.valid_to else None) if day is not None), default=None)
    if end is not None and end < start:
        return None
    return {"from": start, "through": end}


def _relationship(row, job, as_of):
    room = row.project_room
    scope = "ROOM" if room else "PROJECT_MANAGEMENT" if row.role_code in MANAGEMENT_ROLE_NAMES else "PROJECT_STAFFING"
    return {
        "relationship_id": row.pk, "project_id": row.project_id,
        "project_code": row.project.project_code, "project_name": row.project.name,
        "project_room_id": row.project_room_id, "room_name": room.room.name if room else None,
        "room_code": room.room.room_code if room else None, "scope_code": scope,
        "role_code": row.role_code, "role_name": row.role_name_snapshot,
        "valid_from": row.valid_from, "valid_to": row.valid_to, "status_code": row.status_code,
        "state_code": _state(row, as_of), "employment_overlap": _employment_overlap(row, job),
    }


def list_employee_project_history(*, employee_id, employment_id, window="ALL", page=1, as_of=None):
    """分页返回以稳定员工为键的关系，任用只用于对照或日期筛选。"""
    employee_id = _record_id(employee_id, "employee_id")
    employment_id = _record_id(employment_id, "employment_id")
    if window not in ("ALL", "SELECTED") or type(page) is not int or page < 1:
        raise ValidationError("请选择有效的时间范围和页码。")
    if as_of is None:
        as_of = timezone.localdate(timezone=timezone.get_default_timezone())
    if type(as_of) is not date:
        raise ValidationError("请选择有效的状态核对日期。")
    employee = Employee.objects.filter(pk=employee_id).only("full_name").first()
    if employee is None:
        return None
    job = Employment.objects.filter(pk=employment_id, employee_id=employee_id, status_code=RecordStatus.CONFIRMED).only(
        "employee_no", "hired_on", "left_on",
    ).first()
    if job is None:
        return None
    rows = ProjectMember.objects.filter(employee_id=employee_id).select_related("project", "project_room__room")
    if window == "SELECTED":
        rows = rows.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=job.hired_on))
        if job.left_on is not None:
            rows = rows.filter(valid_from__lte=job.left_on)
    total = rows.count()
    page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
    start = (page - 1) * PAGE_SIZE
    items = rows.order_by("-valid_from", "-pk")[start:start + PAGE_SIZE]
    return {
        "employee": {"id": employee.pk, "name": employee.full_name},
        "employment": {"id": job.pk, "employee_no": job.employee_no, "hired_on": job.hired_on, "left_on": job.left_on},
        "window": window, "as_of": as_of, "page": page, "page_size": PAGE_SIZE, "total": total,
        "items": [_relationship(row, job, as_of) for row in items],
    }
