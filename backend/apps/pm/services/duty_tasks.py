"""从本人已发布排班或其有效直播间角色解析服务器可信的待办和授权归属。"""

from datetime import date, datetime, time, timedelta
import re

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.pm.models import DutyTask, ProjectMember, ScheduleReleaseItem, ShiftParticipant
from apps.pm.self_gsv_declaration import FIELDS, RESOURCE, WRITE
from apps.pm.services.operations import _project_version_at
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied


MEMBER_LINKS = ("employee", "project_room__room", "project")
TASK_LINKS = tuple("member__" + name for name in MEMBER_LINKS) + ("project_version", "shift")
TEMP_KEY = re.compile(r"t:([1-9][0-9]{0,17}):(\d{4}-\d{2}-\d{2}):([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})")
SHIFT_KEY = re.compile(r"s:([1-9][0-9]{0,17}):([1-9][0-9]{0,17})")


def query_tasks():
    return DutyTask.objects.select_related(*TASK_LINKS)


def active_members(day):
    """排班候选和临时顶班均仅接受时段有效的直播间业务角色。"""
    return ProjectMember.objects.select_related(*MEMBER_LINKS).filter(
        role_code__in=("HOST", "CONTROL"), status_code="CONFIRMED", valid_from__lte=day,
        project_room__status_code="CONFIRMED", project_room__valid_from__lte=day,
        project__starts_on__lte=day,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=day),
             Q(project_room__valid_to__isnull=True) | Q(project_room__valid_to__gt=day),
             Q(project__ends_on__isnull=True) | Q(project__ends_on__gte=day))


def roster():
    release = ScheduleReleaseItem.objects.filter(
        shift_id=OuterRef("shift_id"), shift_revision_no=OuterRef("shift__current_revision_no"),
        release__status_code="PUBLISHED",
    )
    return ShiftParticipant.objects.select_related(
        "shift__project_version", "member__employee", "member__project_room__room", "member__project",
    ).filter(Exists(release), shift__status_code="PUBLISHED", role_code__in=("HOST", "CONTROL"),
             member__status_code="CONFIRMED", employee_id=F("member__employee_id"),
             role_code=F("member__role_code"), shift__project_room_id=F("member__project_room_id"),
             member__valid_from__lte=F("shift__business_date"),
             ).filter(Q(member__valid_to__isnull=True) | Q(member__valid_to__gt=F("shift__business_date")))


def planned(row):
    shift = row.shift
    version = shift.project_version or _project_version_at(row.member.project_id, shift.planned_start_at)
    return DutyTask(key=f"s:{shift.pk}:{row.member_id}", member=row.member, shift=shift,
                    project_version=version, business_date=shift.business_date, shift_revision=shift.current_revision_no,
                    planned_start_at=shift.planned_start_at, planned_end_at=shift.planned_end_at)


def temporary(member, day, key=""):
    noon = timezone.make_aware(datetime.combine(day, time(12)))
    version = _project_version_at(member.project_id, noon)
    return DutyTask(key=key, member=member, business_date=day, project_version=version)


def original_day(task):
    return task.shift.business_date if task.shift_id else date.fromisoformat(TEMP_KEY.fullmatch(task.key)[2])


def observation_days(task):
    # 运营可按跨月直播场次改归业务日，仍允许按原班次日期核对已留存的过零点证据。
    origin = original_day(task)
    return {origin, origin + timedelta(days=1), task.business_date, task.business_date + timedelta(days=1)}


def task_for(key):
    if not isinstance(key, str) or len(key) > 96:
        raise ValidationError("请选择有效的直播班次。")
    stored = query_tasks().filter(key=key).first()
    if stored:
        return stored
    match = SHIFT_KEY.fullmatch(key)
    if match:
        row = roster().filter(shift_id=int(match[1]), member_id=int(match[2])).first()
        if row:
            return planned(row)
    match = TEMP_KEY.fullmatch(key)
    if match:
        try:
            day = date.fromisoformat(match[2])
        except ValueError as exc:
            raise ValidationError("业务日无效。") from exc
        member = active_members(day).filter(pk=int(match[1])).first()
        if member:
            return temporary(member, day, key)
    raise PolicyDenied()


def require_task(context, task, action):
    """服务器从人员、项目历史版本生成归属；客户端的角色和项目完全不参与授权。"""
    uid = context.current_user().pk
    owner = task.member.employee.account_id
    ownership = Ownership(owner_user_id=owner, department_id=task.project_version.department_id)
    states = context.read_fields(RESOURCE, "view", ownership)
    if any(states.get(key) != "PLAIN" for key in FIELDS):
        raise PolicyDenied("field")
    if action in ("review", "confirm_duty_gsv"):
        if uid == owner:
            raise PolicyDenied()
        context.require_object(RESOURCE, action, ownership)
    elif uid != owner:
        raise PolicyDenied()
    elif action == "create":
        context.require_write_fields(RESOURCE, "create", ownership, WRITE)


def can(context, task, action):
    try:
        require_task(context, task, action)
        return True
    except PolicyDenied:
        return False


def complementary_sides(task, other):
    """发布班必须为同岗位、同房间的相邻两班。临时班留待按实播证据核准。"""
    if (task.member.project_room_id != other.member.project_room_id or task.member.role_code != other.member.role_code
        or task.member.employee_id == other.member.employee_id or abs(task.business_date - other.business_date).days > 1):
        return ()
    if not task.shift_id or not other.shift_id:
        return ("start", "end")
    if task.planned_end_at == other.planned_start_at:
        return ("end",)
    if task.planned_start_at == other.planned_end_at:
        return ("start",)
    return ()


def peer_choices(task):
    day = task.business_date
    window = (day - timedelta(days=1), day + timedelta(days=1))
    planned_rows = roster().filter(shift__project_room_id=task.member.project_room_id,
                                   role_code=task.member.role_code, shift__business_date__range=window)
    substitutes = query_tasks().filter(member__project_room_id=task.member.project_room_id,
                                       member__role_code=task.member.role_code, shift=None, business_date__range=window)
    options = []
    for row in [*(planned(r) for r in planned_rows), *substitutes]:
        for side in complementary_sides(task, row):
            options.append(dict(key=row.key, side=side, employee_name=row.member.employee.full_name,
                                planned_start_at=row.planned_start_at, planned_end_at=row.planned_end_at))
    return options
