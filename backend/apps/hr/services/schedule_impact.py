"""按员工查询未来班次的人事覆盖，不修改项目排班。"""

from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Prefetch
from django.utils import timezone

from apps.hr.models import Employment, RecordStatus
from apps.pm.schedule_models import Shift, ShiftParticipant
from apps.pm.services.operations import ROOM_ROLE_NAMES
from apps.pm.services.schedule_staffing import BLOCKED_CODES
from apps.pm.services.scheduling import get_shift_staffing_reviews


PAGE_SIZE = 15
MAX_DAYS = 31


def _person_sources(rows, employee_id):
    """限定到本员工并仅输出档案核对所需的任用、任职和角色。"""
    result = []
    for row in rows:
        if row.get("employee_id") != employee_id:
            continue
        result.append({
            "role_code": row["role_code"],
            "employment_id": row.get("employment_id"),
            "employment_hired_on": row.get("employment_hired_on"),
            "employment_left_on": row.get("employment_left_on"),
            "assignments": [{
                "id": segment.get("assignment_id"),
                "valid_from": segment.get("assignment_valid_from"),
                "valid_to": segment.get("assignment_valid_to"),
                "department_name": segment.get("department_name"),
                "position_name": segment.get("position_name"),
            } for segment in (row.get("assignments") or [row]) if segment.get("assignment_id") is not None],
        })
    return result


def _shift_item(shift, review, appointment):
    employee_id = appointment.employee_id
    baseline = _person_sources(review.get("baseline_participants", []), employee_id)
    current = _person_sources(review["participants"], employee_id)
    issues = [{
        "code": issue["code"], "role_code": issue["role_code"], "effective_on": issue["effective_on"],
    } for issue in review["issues"] if issue["employee_id"] == employee_id]
    if any(issue["code"] in BLOCKED_CODES for issue in issues):
        person_status = "BLOCKED"
    elif issues:
        person_status = "REVIEW_REQUIRED"
    else:
        person_status = "CLEAR"
    zone = timezone.get_default_timezone()
    room = shift.project_room
    return {
        "id": shift.pk, "shift_key": shift.shift_key, "revision_no": shift.current_revision_no, "shift_code": shift.shift_code,
        "business_date": shift.business_date, "status_code": shift.status_code,
        "planned_start_at": timezone.localtime(shift.planned_start_at, zone),
        "planned_end_at": timezone.localtime(shift.planned_end_at, zone),
        "project_id": room.project_id, "project_code": room.project.project_code,
        "project_name": shift.project_version.project_name_snapshot if shift.project_version_id else room.project.name,
        "project_room_id": room.pk, "room_name": room.room.name,
        "roles": [{"code": person.role_code, "name": ROOM_ROLE_NAMES.get(person.role_code, person.role_code)}
                  for person in shift.selected_staff],
        "person_status": person_status, "issues": issues, "baseline": baseline, "current": current,
        "selected_employment_in_baseline": any(row["employment_id"] == appointment.pk for row in baseline),
        "selected_employment_is_current": any(row["employment_id"] == appointment.pk for row in current),
    }


def list_employee_schedule_impact(*, employee_id, employment_id, date_from, date_to, page=1):
    """读取日期范围内尚未开始的计划及所选员工的已留存、当前任用证据。"""
    if type(date_from) is not date or type(date_to) is not date or not 0 <= (date_to - date_from).days < MAX_DAYS:
        raise ValidationError("请选择不超过 31 天的有效排班业务日范围。")
    if type(page) is not int or not 1 <= page <= 2**31 - 1:
        raise ValidationError("请选择有效的页码。")
    appointment = Employment.objects.filter(pk=employment_id, employee_id=employee_id, status_code=RecordStatus.CONFIRMED).first()
    if appointment is None:
        return None

    # 先用人员外键和日期筛选、分页，再批量读取当前页的 PM 复核证据。
    people = ShiftParticipant.objects.filter(employee_id=employee_id).order_by("display_order", "role_code")
    shifts = Shift.objects.filter(
        Exists(people.filter(shift_id=OuterRef("pk"))),
        business_date__range=(date_from, date_to), planned_start_at__gte=timezone.now(),
    ).exclude(status_code=Shift.Status.CANCELLED).order_by("planned_start_at", "pk")
    total = shifts.count()
    page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
    start = (page - 1) * PAGE_SIZE
    window = list(shifts.select_related(
        "project_room__project", "project_room__room", "project_version",
    ).prefetch_related(Prefetch("participants", queryset=people, to_attr="selected_staff"))[start:start + PAGE_SIZE])
    reviews = get_shift_staffing_reviews(window, include_baseline=True) if window else {}
    return {
        "employee_id": employee_id, "employment_id": appointment.pk, "employee_no": appointment.employee_no,
        "date_from": date_from, "date_to": date_to, "page": page, "page_size": PAGE_SIZE, "total": total,
        "items": [_shift_item(shift, reviews[shift.pk], appointment) for shift in window],
    }
