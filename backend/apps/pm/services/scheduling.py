"""按项目、直播间及人员锁维护计划班次和发布证据。"""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.hr.models import Employee
from apps.pm.duty_models import DutyTask
from apps.pm.models import ConfirmationStatus, LiveRoom, LiveSession, ProjectMember, ProjectVersion
from apps.pm.schedule_models import (
    ScheduleNotification,
    ScheduleRelease,
    ScheduleReleaseItem,
    Shift,
    ShiftChange,
    ShiftParticipant,
    ShiftRegistration,
    ShiftTemplate,
)
from apps.pm.services.operations import (
    ROOM_ROLE_NAMES,
    _decimal,
    _get,
    _locked_room,
    _project_lock,
    _required_text,
    _validate_dates,
    _validate_day_scope,
    _validate_time_scope,
    _validate_times,
)
from apps.pm.services.schedule_staffing import (
    StaffingReviewError, StaffingScope, check_staffing, freeze_staffing, load_staffing_sources, lock_schedule_employees,
)


PARTICIPANT_FIELDS = ("employee_id", "member_id", "role_code", "performance_share", "display_order")
SHIFT_HISTORY_DAYS = 3
SHIFT_REVIEW_DAYS = 2


class ShiftConflictError(ValidationError):
    """提交时直播间或员工已被其他班次占用，工作台只提示冲突，不暴露其他班次。"""


def _optional_text(value, field, maximum=4000):
    if value is None:
        return None
    if not isinstance(value, str) or len(value.strip()) > maximum:
        raise ValidationError({field: f"请使用不超过 {maximum} 字的文本。"})
    return value.strip() or None


def _record_id(value, field):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({field: "请选择有效记录。"})
    return value


def _shift_code(value):
    code = _required_text(value, "shift_code", 32)
    if code not in Shift.Code.values:
        raise ValidationError({"shift_code": "请选择 A 至 E 班。"})
    return code


def _project_end(project):
    # 项目结束日包含当日，其他业务期间用左闭右开区间。
    if project.ends_on is None or project.ends_on == date.max:
        return None
    return project.ends_on + timedelta(days=1)


def _period(room, business_date, start, end):
    if type(business_date) is not date or end is None:
        raise ValidationError({"business_date": "计划须包含业务日期和完整起止时刻。"})
    if room.status_code != ConfirmationStatus.CONFIRMED:
        raise ValidationError({"project_room_id": "排班须关联已确认的项目直播间。"})
    _validate_times(start, end, "planned_end_at")
    zone = timezone.get_default_timezone()
    try:
        start_day = timezone.localtime(start, zone).date()
        end_day = timezone.localtime(end, zone).date()
    except OverflowError as exc:
        raise ValidationError({"business_date": "计划时段超出可用日期。"}) from exc
    if start_day != business_date:
        raise ValidationError({"planned_start_at": "计划开始时刻须在所选业务日内。"})
    # 下班读数按实际钟点归日，即使结束恰好是零点，也只能落在业务日或次日。
    if (end_day - business_date).days > 1:
        raise ValidationError({"planned_end_at": "计划结束须在业务日或次日内，请拆分跨两个午夜的班次。"})
    _validate_time_scope(start, end, room.valid_from, room.valid_to, "project_room_id")
    project = room.project
    _validate_time_scope(start, end, project.starts_on, _project_end(project), "project_id")


def _shift_age(business_date):
    """按系统业务时区计算过去的自然日，未来排班返回负数。"""
    return (timezone.localdate(timezone=timezone.get_default_timezone()) - business_date).days


def within_shift_change_window(business_date):
    """工作台补录和回改共用三天期限，避免生成无法纠错的历史草稿。"""
    return _shift_age(business_date) <= SHIFT_HISTORY_DAYS


def validate_new_shift_period(room, business_date, start, end):
    """交互建班及快捷关联先验证补录期限，留存的历史记录仍可回查。"""
    _period(room, business_date, start, end)
    if not within_shift_change_window(business_date):
        raise ValidationError({"business_date": "计划班次最多补录三天。"})


def _template_times(template, business_date):
    zone = timezone.get_default_timezone()
    try:
        end_day = business_date + timedelta(days=template.end_day_offset)
    except OverflowError as exc:
        raise ValidationError({"business_date": "模板的跨日时段超出可用日期。"}) from exc
    return (
        datetime.combine(business_date, template.start_time, tzinfo=zone),
        datetime.combine(end_day, template.end_time, tzinfo=zone),
    )


@transaction.atomic
def save_shift_template(
    *, project_room_id, shift_code, start_time, end_time, valid_from, valid_to=None,
    end_day_offset=0, actor_id=None,
):
    """登记 A～E 班的有效钟点版本，后续模板只影响新计划。"""
    code = _shift_code(shift_code)
    _validate_dates(valid_from, valid_to)
    if (
        type(start_time) is not time or start_time.tzinfo is not None
        or type(end_time) is not time or end_time.tzinfo is not None
        or type(end_day_offset) is not int or end_day_offset not in (0, 1)
        or (end_day_offset == 0 and end_time <= start_time)
    ):
        raise ValidationError({"end_time": "请填写本地起止钟点，结束须晚于开始且在当天或次日内。"})

    room = _locked_room(_record_id(project_room_id, "project_room_id"))
    if room.status_code != ConfirmationStatus.CONFIRMED:
        raise ValidationError({"project_room_id": "请先确认项目直播间关联。"})
    _validate_day_scope(valid_from, valid_to, room.valid_from, room.valid_to, "valid_to")
    _validate_day_scope(valid_from, valid_to, room.project.starts_on, _project_end(room.project), "valid_to")
    versions = ShiftTemplate.objects.filter(project_room=room, shift_code=code)
    existing = versions.filter(valid_from=valid_from).first()
    if existing:
        if (existing.start_time, existing.end_time, existing.end_day_offset, existing.valid_to) == (
            start_time, end_time, end_day_offset, valid_to,
        ):
            return existing
        raise ValidationError({"valid_from": "该班次已有同日起效的模板版本。"})

    overlaps = versions.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=valid_from))
    if valid_to is not None:
        overlaps = overlaps.filter(valid_from__lt=valid_to)
    # 有结束日的项目也可自新起始日换班次版本。旧版本仍覆盖此前的业务日。
    previous = overlaps.filter(valid_from__lt=valid_from).order_by("-valid_from").first()
    if overlaps.exclude(pk=previous.pk if previous else None).exists():
        raise ValidationError({"valid_from": "该班次的模板有效期间与其他版本重叠。"})
    if previous:
        previous.valid_to = valid_from
        previous.updated_by_id = actor_id
        previous.save(update_fields=("valid_to", "updated_by", "updated_at"))
    return ShiftTemplate.objects.create(
        project_room=room, shift_code=code, start_time=start_time, end_time=end_time,
        end_day_offset=end_day_offset, valid_from=valid_from, valid_to=valid_to,
        created_by_id=actor_id, updated_by_id=actor_id,
    )


def _parse_participants(participants):
    if not isinstance(participants, (tuple, list)) or not participants:
        raise ValidationError({"participants": "至少选择一名计划参与人员。"})
    rows = []
    seen = set()
    host_shares = []
    for item in participants:
        if not isinstance(item, dict) or item.keys() - set(PARTICIPANT_FIELDS):
            raise ValidationError({"participants": "计划参与项的格式无效。"})
        employee_id = _record_id(item.get("employee_id"), "employee_id")
        member_id = item.get("member_id")
        if member_id is not None:
            _record_id(member_id, "member_id")
        role = _required_text(item.get("role_code"), "role_code", 32)
        if role not in ROOM_ROLE_NAMES or (employee_id, role) in seen:
            raise ValidationError({"participants": "请选择有效的直播间角色，同一人员和角色不可重复。"})
        seen.add((employee_id, role))
        order = item.get("display_order", 0)
        if type(order) is not int or not 0 <= order <= 2**31 - 1:
            raise ValidationError({"display_order": "人员排序须为有效的非负整数。"})
        share = _decimal(item.get("performance_share"), "performance_share", 12, 8)
        if share is not None and (role != "HOST" or not Decimal("0.10") <= share <= Decimal("1")):
            raise ValidationError({"performance_share": "主播计划份额须在 10% 至 100% 之间。"})
        if role == "HOST":
            host_shares.append(share)
        rows.append({
            "employee_id": employee_id, "member_id": member_id, "role_code": role,
            "performance_share": share, "display_order": order,
        })
    if len(host_shares) > 2:
        raise ValidationError({"participants": "一个计划班次最多安排两名主播。"})
    if len(host_shares) == 2 and (None in host_shares or sum(host_shares) > 1):
        raise ValidationError({"performance_share": "双主播均须填写计划份额，合计不能超过 100%。"})
    return sorted(rows, key=lambda row: (row["display_order"], row["employee_id"], row["role_code"]))


def overlapping_shifts(start, end, *, exclude_shift_id=None):
    """候选查询与提交校验共用冲突范围，允许前后两班首尾相接。"""
    overlaps = Shift.objects.filter(planned_start_at__lt=end, planned_end_at__gt=start).exclude(
        status_code=Shift.Status.CANCELLED,
    )
    if exclude_shift_id is not None:
        overlaps = overlaps.exclude(pk=exclude_shift_id)
    return overlaps


def _plan_conflicts(room, start, end, rows, *, exclude_shift_id=None):
    """跨项目检查物理直播间和员工，多个员工按主键顺序加锁。"""
    LiveRoom.objects.select_for_update().get(pk=room.room_id)
    employee_ids = {row["employee_id"] for row in rows}
    lock_schedule_employees(employee_ids)
    overlaps = overlapping_shifts(start, end, exclude_shift_id=exclude_shift_id)
    if overlaps.filter(project_room__room_id=room.room_id).exists():
        raise ShiftConflictError({"planned_start_at": "该直播间在所选时段已有计划班次。"})
    if overlaps.filter(participants__employee_id__in=employee_ids).exists():
        raise ShiftConflictError({"participants": "所选员工在该时段已有其他计划班次。"})


def _resolve_members(room, start, end, rows):
    """核对确认关系覆盖计划全时段，班次结束于零点时不占用次日。"""
    zone = timezone.get_default_timezone()
    first_day = start.astimezone(zone).date()
    last_day = (end.astimezone(UTC) - timedelta(microseconds=1)).astimezone(zone).date()
    members = ProjectMember.objects.filter(
        project_id=room.project_id, project_room=room, employee_id__in={row["employee_id"] for row in rows},
        status_code=ConfirmationStatus.CONFIRMED, valid_from__lte=first_day,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=last_day))
    matches = {}
    for employee_id, role_code, member_id in members.values_list("employee_id", "role_code", "id"):
        matches.setdefault((employee_id, role_code), []).append(member_id)
    resolved = []
    for row in rows:
        ids = matches.get((row["employee_id"], row["role_code"]), [])
        expected = row["member_id"]
        if (expected is None and len(ids) != 1) or (expected is not None and expected not in ids):
            raise ValidationError({"participants": "员工角色须匹配该项目直播间并覆盖班次全时段。"})
        resolved.append({**row, "member_id": expected if expected is not None else ids[0]})
    return resolved


def _project_version(room, start):
    candidates = ProjectVersion.timeline.filter(project_id=room.project_id, effective_from_at__lte=start)
    matches = list(candidates.filter(Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=start))[:2])
    if len(matches) > 1:
        raise ValidationError({"planned_start_at": "计划开始时刻对应多个项目归属版本。"})
    return matches[0].id if matches else None


def _current_rows(shift):
    return list(shift.participants.order_by("display_order", "employee_id", "role_code").values(*PARTICIPANT_FIELDS))


def _current_staffing_baselines(shifts):
    snapshots = ShiftChange.objects.filter(
        shift_id__in=[shift.pk for shift in shifts], revision_no=F("shift__current_revision_no"), applied_at__isnull=False,
    ).values_list("shift_id", "after_snapshot")
    return {shift_id: snapshot.get("staffing_review") for shift_id, snapshot in snapshots}


def _staffing_scope(shift, rows, *, start=None, end=None):
    return StaffingScope(shift.project_room_id, start or shift.planned_start_at, end or shift.planned_end_at,
                         rows, shift.pk, shift.current_revision_no)


def _planned_employee_ids(rows):
    return {row["employee_id"] for row in rows}


def get_shift_staffing_reviews(shifts, *, include_baseline=False):
    """查询当前班次的人事覆盖和待复核事项，写入时会重新验证摘要。"""
    shifts = list(shifts)
    active = [shift for shift in shifts if shift.status_code != Shift.Status.CANCELLED]
    baselines = _current_staffing_baselines(active)
    rows_by_shift = defaultdict(list)
    rows = ShiftParticipant.objects.filter(shift_id__in=[shift.pk for shift in active]).order_by(
        "shift_id", "display_order", "employee_id", "role_code",
    ).values("shift_id", *PARTICIPANT_FIELDS)
    for row in rows:
        rows_by_shift[row.pop("shift_id")].append(row)
    for shift in active:
        current_rows = rows_by_shift[shift.pk]
        if any(row["member_id"] is None for row in current_rows):
            try:
                rows_by_shift[shift.pk] = _resolve_members(shift.project_room, shift.planned_start_at, shift.planned_end_at, current_rows)
            except ValidationError:
                # 旧班次仍可查询。实际复核、调班和发布会拒绝无效项目成员。
                pass
    scopes = [_staffing_scope(shift, rows_by_shift[shift.pk]) for shift in active]
    sources = load_staffing_sources(scopes)
    result = {scope.shift_id: check_staffing(scope, baselines.get(scope.shift_id), _planned_employee_ids(scope.rows), sources)
              for scope in scopes}
    if include_baseline:
        for scope in scopes:
            accepted = baselines.get(scope.shift_id) or {}
            result[scope.shift_id]["baseline_participants"] = accepted.get("participants", [])
    for shift in shifts:
        if shift.status_code == Shift.Status.CANCELLED:
            result[shift.pk] = {"status_code": "CLEAR", "fingerprint": None, "issues": [], "participants": []}
    return result


def _serialized_time(value):
    return value.astimezone(UTC).isoformat()


def _serialized_participants(rows):
    return [
        {
            **row, "performance_share": format(row["performance_share"], ".8f")
            if row["performance_share"] is not None else None,
        }
        for row in rows
    ]


def _snapshot(shift, rows=None, *, staffing_review=None):
    """保存足以还原该版本的时间、范围、角色及展示名称。"""
    room = shift.project_room
    participants = _serialized_participants(_current_rows(shift) if rows is None else rows)
    names = dict(Employee.objects.filter(
        pk__in={row["employee_id"] for row in participants},
    ).values_list("pk", "full_name"))
    snapshot = {
        "shift_id": shift.id, "shift_key": shift.shift_key, "shift_code": shift.shift_code,
        "template_id": shift.template_id, "project_room_id": shift.project_room_id,
        "project_version_id": shift.project_version_id, "project_name": room.project.name,
        "room_code": room.room.room_code, "room_name": room.room.name,
        "business_date": shift.business_date.isoformat(), "revision_no": shift.current_revision_no,
        "planned_start_at": _serialized_time(shift.planned_start_at),
        "planned_end_at": _serialized_time(shift.planned_end_at),
        "status_code": shift.status_code, "cancel_reason": shift.cancel_reason,
        "participants": [{**row, "employee_name": names[row["employee_id"]]} for row in participants],
    }
    if staffing_review is not None:
        snapshot["staffing_review"] = staffing_review
    return snapshot


def _create_retry_matches(shift, room, template_id, code, day, start, end, rows):
    if shift.project_room_id != room.id:
        return False
    initial = shift.changes.filter(base_revision_no=0, revision_no=1).first()
    if initial is None:
        return False
    snapshot = initial.after_snapshot
    if (
        snapshot["template_id"] != template_id or snapshot["shift_code"] != code
        or snapshot["business_date"] != day.isoformat() or snapshot["planned_start_at"] != _serialized_time(start)
        or snapshot["planned_end_at"] != _serialized_time(end)
    ):
        return False
    original = snapshot["participants"]
    requested = _serialized_participants(rows)
    return len(original) == len(requested) and all(
        all(saved[field] == current[field] for field in PARTICIPANT_FIELDS if field != "member_id")
        and (current["member_id"] is None or current["member_id"] == saved["member_id"])
        for saved, current in zip(original, requested)
    )


def _write_participants(shift, rows, actor_id):
    # 原样保留未变动的参与记录及其创建人，单独排场控不会重建主播记录。
    previous = {(item.employee_id, item.role_code): item for item in shift.participants.all()}
    additions = []
    for row in rows:
        existing = previous.get((row["employee_id"], row["role_code"]))
        if existing and all(getattr(existing, key) == value for key, value in row.items()):
            del previous[(existing.employee_id, existing.role_code)]
        else:
            additions.append(row)
    if previous:
        shift.participants.filter(pk__in=[item.pk for item in previous.values()]).delete()
    ShiftParticipant.objects.bulk_create([
        ShiftParticipant(shift=shift, created_by_id=actor_id, updated_by_id=actor_id, **row)
        for row in additions
    ])


@transaction.atomic
def create_shift(
    *, project_room_id, shift_key, business_date, participants, template_id=None, shift_code=None,
    planned_start_at=None, planned_end_at=None, actor_id=None, empty_slot=False,
):
    """生成计划和第 1 版修订。同一稳定标识只接受原始内容的重试。"""
    key = _required_text(shift_key, "shift_key", 64)
    if type(business_date) is not date:
        raise ValidationError({"business_date": "请选择计划业务日。"})
    rows = [] if empty_slot and shift_code == Shift.CUSTOM and participants == [] else _parse_participants(participants)
    room = _locked_room(_record_id(project_room_id, "project_room_id"))
    if template_id is not None:
        template = _get(ShiftTemplate.objects, "template_id", pk=_record_id(template_id, "template_id"), project_room=room)
        if planned_start_at is not None or planned_end_at is not None or shift_code not in (None, template.shift_code):
            raise ValidationError({"template_id": "请使用模板时段，或在不选模板时填写独立班次时段。"})
        code = template.shift_code
        start, end = _template_times(template, business_date)
    else:
        template = None
        code = Shift.CUSTOM if shift_code == Shift.CUSTOM else _shift_code(shift_code)
        start, end = planned_start_at, planned_end_at
        if end is None:
            raise ValidationError({"planned_end_at": "请填写结束时刻。"})
        _validate_times(start, end, "planned_end_at")

    existing = Shift.objects.filter(shift_key=key).first()
    if existing is not None:
        if _create_retry_matches(existing, room, template_id, code, business_date, start, end, rows):
            return existing
        raise ValidationError({"shift_key": "该排班标识已对应其他创建内容。"})
    if template is not None and (
        not template.is_active or business_date < template.valid_from
        or (template.valid_to is not None and business_date >= template.valid_to)
    ):
        raise ValidationError({"template_id": "模板在所选业务日无效。"})
    _period(room, business_date, start, end)
    _plan_conflicts(room, start, end, rows)
    rows = _resolve_members(room, start, end, rows)
    scope = StaffingScope(room.pk, start, end, rows)
    review = check_staffing(scope, None, set(), load_staffing_sources([scope]))
    if review["status_code"] != "CLEAR":
        raise StaffingReviewError(review)
    now = timezone.now()
    version_id = _project_version(room, start)
    try:
        with transaction.atomic():
            shift = Shift.objects.create(
                project_room=room, template=template, project_version_id=version_id,
                shift_key=key, shift_code=code, business_date=business_date,
                planned_start_at=start, planned_end_at=end, last_changed_at=now,
                created_by_id=actor_id, updated_by_id=actor_id,
            )
    except IntegrityError as exc:
        if Shift.objects.filter(shift_key=key).exists():
            raise ValidationError({"shift_key": "该排班标识已对应其他创建内容。"}) from exc
        raise
    _write_participants(shift, rows, actor_id)
    ShiftChange.objects.create(
        shift=shift, revision_no=1, base_revision_no=0, before_snapshot={},
        after_snapshot=_snapshot(shift, rows, staffing_review=freeze_staffing(review, mode="INITIAL", reason=None, reviewed_at=now)),
        review_status_code=ShiftChange.Review.NOT_REQUIRED,
        applied_at=now, created_by_id=actor_id, updated_by_id=actor_id,
    )
    return shift


def _lock_shift(shift_id):
    reference = _get(
        Shift.objects.select_related("project_room"), "shift_id", pk=_record_id(shift_id, "shift_id"),
    )
    _locked_room(reference.project_room_id)
    return _get(Shift.objects.select_for_update(), "shift_id", pk=shift_id)


def _review_required(shift, reason):
    """按所记录的历史回改规则区分是否进入审核。"""
    days = _shift_age(shift.business_date)
    if days > SHIFT_HISTORY_DAYS:
        raise ValidationError({"business_date": "计划班次最多回改三天。"})
    if days >= 1 and not reason:
        raise ValidationError({"reason": "回改历史班次须填写原因。"})
    return days >= SHIFT_REVIEW_DAYS


def _rows_from_snapshot(snapshot):
    return _parse_participants([
        {field: row[field] for field in PARTICIPANT_FIELDS}
        for row in snapshot["participants"]
    ])


def with_execution(query):
    """同页一次判断是否已经产生岗位交接或关联实播，不把实际业务数据交给排班页面。"""
    return query.annotate(
        has_duty=Exists(DutyTask.objects.filter(shift_id=OuterRef("pk"))),
        has_report=Exists(ShiftRegistration.objects.filter(
            shift_id=OuterRef("pk"), shift_revision=OuterRef("current_revision_no"), status="PENDING",
        )),
        has_live=Exists(LiveSession.objects.filter(planned_shift_id=OuterRef("pk"))),
    )


def withdrawal_mode(shift):
    """未执行的发布可撤回，历史回改仍按原期限和审批规则办理。"""
    if shift.status_code != Shift.Status.PUBLISHED or shift.has_duty or shift.has_live or shift.has_report:
        return None
    days = _shift_age(shift.business_date)
    if days > SHIFT_HISTORY_DAYS:
        return None
    return "REVIEW" if days >= SHIFT_REVIEW_DAYS else "DIRECT"


def _withdrawal_items(shift, release_id):
    """项目已加锁，重查当前发布和执行状态，防止晚到的撤销覆盖新版本或实播。"""
    current = with_execution(Shift.objects.filter(pk=shift.pk)).get()
    if not withdrawal_mode(current):
        raise ShiftConflictError("该班次已执行或超出回改期限。")
    items = list(ScheduleReleaseItem.objects.select_for_update().filter(
        shift=shift, shift_revision_no=shift.current_revision_no, release__status_code=ScheduleRelease.Status.PUBLISHED,
    ).order_by("-release_id"))
    if not items or items[0].release_id != release_id:
        raise ShiftConflictError("发布版本已变化。")
    return items


def _apply_withdrawal(shift, after, actor_id, now, items=None):
    """仅修改当前计划的状态和版本。历史发布快照、人员和已送达的回执继续保留。"""
    if items is None:
        items = _withdrawal_items(shift, after["withdrawn_release_id"])
    shift.status_code = Shift.Status.DRAFT
    shift.current_revision_no = after["revision_no"]
    shift.last_changed_at = now
    shift.updated_by_id = actor_id
    shift.save(update_fields=("status_code", "current_revision_no", "last_changed_at", "updated_by", "updated_at"))
    # 待发通知以整个批次快照为单位，旧内容已失效。其他班次的发布状态不变。
    ScheduleNotification.objects.filter(
        release_id__in=[item.release_id for item in items],
        status_code__in=(ScheduleNotification.Status.PENDING, ScheduleNotification.Status.FAILED),
    ).update(status_code=ScheduleNotification.Status.SUPERSEDED, updated_by_id=actor_id, updated_at=now)


@transaction.atomic
def withdraw_publication(*, shift_id, release_id, base_revision_no, reason, actor_id):
    """撤销单个时段的发布，生成保留时间和人员的草稿修订，不取消班次。"""
    shift = _lock_shift(shift_id)
    reason = _required_text(reason, "change_reason", 4000)
    if shift.current_revision_no != _record_id(base_revision_no, "base_revision_no") or shift.changes.filter(
        review_status_code=ShiftChange.Review.PENDING,
    ).exists():
        raise ShiftConflictError("班次已有新版本或正在审核。")
    items = _withdrawal_items(shift, _record_id(release_id, "release_id"))
    before = items[0].published_snapshot
    latest = shift.changes.order_by("-revision_no").values_list("revision_no", flat=True).first()
    revision = max(latest or 0, base_revision_no) + 1
    after = {**before, "status_code": Shift.Status.DRAFT, "revision_no": revision,
             "withdrawn_release_id": release_id}
    pending = _review_required(shift, reason)
    now = timezone.now()
    if not pending:
        _apply_withdrawal(shift, after, actor_id, now, items)
    return ShiftChange.objects.create(
        shift=shift, revision_no=revision, base_revision_no=base_revision_no,
        reason=reason, before_snapshot=before, after_snapshot=after,
        review_status_code=ShiftChange.Review.PENDING if pending else ShiftChange.Review.NOT_REQUIRED,
        applied_at=None if pending else now, created_by_id=actor_id, updated_by_id=actor_id,
    )


def _apply_shift(shift, snapshot, rows, actor_id, now):
    shift.planned_start_at = datetime.fromisoformat(snapshot["planned_start_at"])
    shift.planned_end_at = datetime.fromisoformat(snapshot["planned_end_at"])
    shift.project_version_id = snapshot["project_version_id"]
    shift.status_code = snapshot["status_code"]
    shift.cancel_reason = snapshot["cancel_reason"]
    shift.current_revision_no = snapshot["revision_no"]
    shift.last_changed_at = now
    shift.updated_by_id = actor_id
    shift.save(update_fields=(
        "planned_start_at", "planned_end_at", "project_version", "status_code",
        "cancel_reason", "current_revision_no", "last_changed_at", "updated_by", "updated_at",
    ))
    if shift.status_code != Shift.Status.CANCELLED:
        _write_participants(shift, rows, actor_id)


@transaction.atomic
def revise_shift(
    *, shift_id, base_revision_no, participants=None, planned_start_at=None, planned_end_at=None,
    cancel=False, reason=None, staffing_fingerprint=None, staffing_reason=None, actor_id=None, person_replacement=None,
    allow_empty_draft=False,
):
    """在指定基线版本申请改班或取消。待审核申请只登记拟改内容。"""
    shift = _lock_shift(shift_id)
    if (not (person_replacement and person_replacement.get("publish_after_review"))
            and shift.registrations.filter(status="PENDING").exists()):
        raise ShiftConflictError("本班已有场次待确认，请先由运营处理登记单。")
    if _record_id(base_revision_no, "base_revision_no") != shift.current_revision_no:
        raise ValidationError({"base_revision_no": "排班已变化，请刷新后基于当前版本修改。"})
    if shift.status_code == Shift.Status.CANCELLED or shift.changes.filter(
        review_status_code=ShiftChange.Review.PENDING,
    ).exists():
        raise ValidationError({"shift_id": "已取消或有待审核申请的班次不能再次修改。"})
    if type(cancel) is not bool:
        raise ValidationError({"cancel": "请选择是否取消班次。"})
    reason = _optional_text(reason, "reason")
    if cancel and (not reason or any(value is not None for value in (participants, planned_start_at, planned_end_at))):
        raise ValidationError({"reason": "取消班次须填写原因，取消时不同时修改时间或人员。"})
    pending = _review_required(shift, reason)
    if person_replacement is not None:
        if not reason or cancel or participants is None or shift.status_code != Shift.Status.PUBLISHED:
            raise ValidationError("已发布班次换人须填写依据并提交人员调整。")
        pending = True
    rows = _current_rows(shift)
    baseline = _current_staffing_baselines([shift]).get(shift.pk)
    before = _snapshot(shift, rows, staffing_review=baseline)
    latest_revision = shift.changes.order_by("-revision_no").values_list("revision_no", flat=True).first() or base_revision_no
    now = timezone.now()
    if cancel:
        after = {**before, "status_code": Shift.Status.CANCELLED, "cancel_reason": reason}
    else:
        start = shift.planned_start_at if planned_start_at is None else planned_start_at
        end = shift.planned_end_at if planned_end_at is None else planned_end_at
        previous_rows = rows
        if allow_empty_draft and participants == [] and shift.status_code == Shift.Status.DRAFT:
            rows = []
        else:
            rows = previous_rows if participants is None else _parse_participants(participants)
        _period(shift.project_room, shift.business_date, start, end)
        _plan_conflicts(shift.project_room, start, end, rows, exclude_shift_id=shift.id)
        rows = _resolve_members(shift.project_room, start, end, rows)
        if (
            start == shift.planned_start_at and end == shift.planned_end_at
            and rows == previous_rows
        ):
            raise ValidationError({"shift_id": "计划时间和人员没有变化。"})
        scope = _staffing_scope(shift, rows, start=start, end=end)
        review = check_staffing(scope, baseline, _planned_employee_ids(previous_rows), load_staffing_sources([scope]))
        staffing_reason = _optional_text(staffing_reason, "staffing_reason")
        staffing_fingerprint = _optional_text(staffing_fingerprint, "staffing_fingerprint", 64)
        if review["status_code"] == "BLOCKED" or (
            (review["status_code"] == "REVIEW_REQUIRED" or staffing_fingerprint is not None)
            and (staffing_fingerprint != review["fingerprint"] or staffing_reason is None)
        ):
            raise StaffingReviewError(review)
        adopted = freeze_staffing(review, mode="SHIFT_CHANGE", reason=staffing_reason, reviewed_at=now)
        # 保留原计划所用模板；手工改班冻结新起止时刻。
        after = _snapshot(shift, rows, staffing_review=adopted)
        after["planned_start_at"] = _serialized_time(start)
        after["planned_end_at"] = _serialized_time(end)
        after["status_code"] = Shift.Status.DRAFT
        if start != shift.planned_start_at:
            after["project_version_id"] = _project_version(shift.project_room, start)
    after["revision_no"] = latest_revision + 1
    if person_replacement is not None:
        after["person_replacement"] = person_replacement
    if not pending:
        _apply_shift(shift, after, rows, actor_id, now)
    return ShiftChange.objects.create(
        shift=shift, revision_no=after["revision_no"], base_revision_no=base_revision_no,
        reason=reason, before_snapshot=before, after_snapshot=after,
        review_status_code=ShiftChange.Review.PENDING if pending else ShiftChange.Review.NOT_REQUIRED,
        applied_at=None if pending else now, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def review_shift_change(*, change_id, approve, review_note=None, actor_id=None):
    """审批待处理的历史改班，批准时重新核对原版本、冲突及人员关系。"""
    if type(approve) is not bool:
        raise ValidationError({"approve": "请选择通过或驳回。"})
    note = _optional_text(review_note, "review_note")
    change = _get(ShiftChange.objects, "change_id", pk=_record_id(change_id, "change_id"))
    shift = _lock_shift(change.shift_id)
    change.refresh_from_db()
    result = ShiftChange.Review.APPROVED if approve else ShiftChange.Review.REJECTED
    if change.after_snapshot.get("person_replacement") and actor_id == change.created_by_id:
        raise ValidationError("请由另一名获授权人员复核本次换班。")
    if change.review_status_code != ShiftChange.Review.PENDING:
        if change.review_status_code == result and change.review_note == note:
            return change
        raise ValidationError({"change_id": "该申请已经完成审核。"})
    now = timezone.now()
    if approve:
        if shift.current_revision_no != change.base_revision_no:
            raise ValidationError({"base_revision_no": "当前计划已变化，不能应用该申请。"})
        _review_required(shift, change.reason)
        after = change.after_snapshot
        if after.get("withdrawn_release_id"):
            _apply_withdrawal(shift, after, actor_id, now)
        elif after["status_code"] != Shift.Status.CANCELLED:
            rows = _rows_from_snapshot(after)
            start = datetime.fromisoformat(after["planned_start_at"])
            end = datetime.fromisoformat(after["planned_end_at"])
            _period(shift.project_room, shift.business_date, start, end)
            _plan_conflicts(shift.project_room, start, end, rows, exclude_shift_id=shift.id)
            rows = _resolve_members(shift.project_room, start, end, rows)
            scope = _staffing_scope(shift, rows, start=start, end=end)
            review = check_staffing(scope, after.get("staffing_review"), _planned_employee_ids(rows), load_staffing_sources([scope]))
            if review["status_code"] != "CLEAR":
                raise StaffingReviewError(review)
            _apply_shift(shift, after, rows, actor_id, now)
        else:
            _apply_shift(shift, after, [], actor_id, now)
        change.applied_at = now
    change.review_status_code = result
    change.reviewed_by_id = actor_id
    change.reviewed_at = now
    change.review_note = note
    change.updated_by_id = actor_id
    change.save(update_fields=(
        "applied_at", "review_status_code", "reviewed_by", "reviewed_at", "review_note", "updated_by", "updated_at",
    ))
    return change


@transaction.atomic
def review_shift_staffing(*, shift_id, base_revision_no, fingerprint, reason, actor_id=None):
    """明确采用已重新核对的人事来源，保留原计划时段和业务角色。"""
    base = _record_id(base_revision_no, "base_revision_no")
    fingerprint = _required_text(fingerprint, "fingerprint", 64)
    reason = _required_text(reason, "reason", 4000)
    shift = _lock_shift(shift_id)
    if shift.registrations.filter(status="PENDING").exists():
        raise ShiftConflictError("本班已有场次待确认，请先由运营处理登记单。")
    if shift.current_revision_no != base:
        # 重送采用原基线、理由和摘要时，原复核结果仍可查。
        existing = shift.changes.filter(
            base_revision_no=base, reason=reason, after_snapshot__staffing_review__mode="RECONFIRMED",
            after_snapshot__staffing_review__fingerprint=fingerprint, applied_at__isnull=False,
        ).first()
        if existing is not None:
            return existing
        raise ValidationError({"base_revision_no": "排班已变化，请刷新后基于当前版本复核。"})
    if shift.status_code == Shift.Status.CANCELLED or shift.changes.filter(review_status_code=ShiftChange.Review.PENDING).exists():
        raise ValidationError({"shift_id": "已取消或有待审核申请的班次不能复核人员来源。"})

    previous_rows = _current_rows(shift)
    _period(shift.project_room, shift.business_date, shift.planned_start_at, shift.planned_end_at)
    lock_schedule_employees(_planned_employee_ids(previous_rows))
    rows = _resolve_members(shift.project_room, shift.planned_start_at, shift.planned_end_at, previous_rows)
    baseline = _current_staffing_baselines([shift]).get(shift.pk)
    scope = _staffing_scope(shift, rows)
    review = check_staffing(scope, baseline, _planned_employee_ids(rows), load_staffing_sources([scope]))
    if review["status_code"] != "REVIEW_REQUIRED" or review["fingerprint"] != fingerprint:
        raise StaffingReviewError(review)
    before = _snapshot(shift, previous_rows, staffing_review=baseline)
    revision = (shift.changes.order_by("-revision_no").values_list("revision_no", flat=True).first() or base) + 1
    now = timezone.now()
    after = _snapshot(shift, rows, staffing_review=freeze_staffing(review, mode="RECONFIRMED", reason=reason, reviewed_at=now))
    after.update(status_code=Shift.Status.DRAFT, revision_no=revision)
    _apply_shift(shift, after, rows, actor_id, now)
    return ShiftChange.objects.create(
        shift=shift, revision_no=revision, base_revision_no=base, reason=reason,
        before_snapshot=before, after_snapshot=after, review_status_code=ShiftChange.Review.NOT_REQUIRED,
        applied_at=now, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def release_schedule(
    *, project_id, release_code, date_from, date_to, shift_revisions,
    base_revision_no=0, publish_note=None, actor_id=None,
):
    """发布最多七个业务日的明确班次版本，可按同一基线重试。"""
    code = _required_text(release_code, "release_code", 64)
    note = _optional_text(publish_note, "publish_note")
    if type(date_from) is not date or type(date_to) is not date or not 0 <= (date_to - date_from).days <= 6:
        raise ValidationError({"date_to": "一次发布须包含一至七个连续业务日。"})
    if type(base_revision_no) is not int or not 0 <= base_revision_no < 2**31 - 1:
        raise ValidationError({"base_revision_no": "发布基线版本无效。"})
    if not isinstance(shift_revisions, dict) or not shift_revisions:
        raise ValidationError({"shift_revisions": "请选择需要发布的班次及版本。"})
    for shift_id, shift_revision in shift_revisions.items():
        _record_id(shift_id, "shift_id")
        _record_id(shift_revision, "shift_revision_no")

    project = _project_lock(_record_id(project_id, "project_id"))
    revision = base_revision_no + 1
    releases = ScheduleRelease.objects.filter(release_code=code)
    existing = releases.filter(revision_no=revision).first()
    if existing is not None:
        if (
            existing.project_id == project.id and existing.status_code == ScheduleRelease.Status.PUBLISHED
            and existing.date_from == date_from and existing.date_to == date_to and existing.publish_note == note
            and dict(existing.items.values_list("shift_id", "shift_revision_no")) == shift_revisions
        ):
            return existing
        raise ValidationError({"release_code": "发布版本已存在，但对应不同内容。"})
    previous = releases.order_by("-revision_no").first()
    if (previous is None and base_revision_no != 0) or (
        previous is not None and (previous.project_id != project.id or previous.revision_no != base_revision_no)
    ):
        raise ValidationError({"base_revision_no": "请选择该项目的当前发布基线。"})
    if date_from < project.starts_on or (project.ends_on is not None and date_to > project.ends_on):
        raise ValidationError({"date_to": "发布日期须落在项目有效期间。"})
    shifts = list(Shift.objects.filter(
        pk__in=shift_revisions, project_room__project=project, business_date__range=(date_from, date_to),
    ).select_related("project_room__project", "project_room__room").order_by("pk"))
    if len(shifts) != len(shift_revisions):
        raise ValidationError({"shift_revisions": "有班次不属于所选项目或发布日期范围。"})
    if any(shift.current_revision_no != shift_revisions[shift.pk] for shift in shifts):
        raise ValidationError({"shift_revisions": "所选班次已有新版本，请刷新后再发布。"})
    # 已发布的原快照仍能重读。新的发布批次须等本次历史调班审批完毕。
    if ShiftChange.objects.filter(shift_id__in=shift_revisions, review_status_code=ShiftChange.Review.PENDING).exists():
        raise ValidationError({"shift_revisions": "所选班次有待审改班，请先完成审核。"})
    cancelled = {shift.id for shift in shifts if shift.status_code == Shift.Status.CANCELLED}
    known_cancelled = set(ScheduleReleaseItem.objects.filter(
        shift_id__in=cancelled, release__status_code=ScheduleRelease.Status.PUBLISHED,
    ).values_list("shift_id", flat=True))
    if known_cancelled != cancelled:
        raise ValidationError({"shift_revisions": "未曾发布的取消班次无须进入发布批次。"})
    baselines = _current_staffing_baselines(shifts)
    active = [shift for shift in shifts if shift.pk not in cancelled]
    active_rows = {shift.pk: _current_rows(shift) for shift in active}
    # 原 A 至 E 班允许主播离职后只保留场控。新模板的空段和仅有场控的时段仍待排主播。
    for shift in active:
        people = active_rows[shift.pk]
        if not people or (shift.shift_code == Shift.CUSTOM and not any(p["role_code"] == "HOST" for p in people)):
            raise ValidationError({"shift_revisions": "请先为待发布时段安排人员。"})
    lock_schedule_employees(row["employee_id"] for rows in active_rows.values() for row in rows)
    scopes = []
    for shift in active:
        _period(shift.project_room, shift.business_date, shift.planned_start_at, shift.planned_end_at)
        rows = _resolve_members(shift.project_room, shift.planned_start_at, shift.planned_end_at, active_rows[shift.pk])
        scopes.append(_staffing_scope(shift, rows))
    sources = load_staffing_sources(scopes)
    for scope in scopes:
        review = check_staffing(scope, baselines.get(scope.shift_id), _planned_employee_ids(scope.rows), sources)
        if review["status_code"] != "CLEAR":
            raise StaffingReviewError(review)

    now = timezone.now()
    try:
        with transaction.atomic():
            release = ScheduleRelease.objects.create(
                project=project, release_code=code, revision_no=revision, date_from=date_from, date_to=date_to,
                status_code=ScheduleRelease.Status.PUBLISHED, published_at=now, published_by_id=actor_id,
                published_department_id=project.department_id,
                publish_note=note, created_by_id=actor_id, updated_by_id=actor_id,
            )
    except IntegrityError as exc:
        if releases.filter(revision_no=revision).exists():
            raise ValidationError({"release_code": "发布版本已存在，但对应不同内容。"}) from exc
        raise

    items = []
    for shift in shifts:
        if shift.status_code == Shift.Status.DRAFT:
            shift.status_code = Shift.Status.PUBLISHED
            shift.updated_by_id = actor_id
            shift.save(update_fields=("status_code", "updated_by", "updated_at"))
        items.append(ScheduleReleaseItem(
            release=release, shift=shift, shift_revision_no=shift.current_revision_no,
            published_snapshot=_snapshot(shift, staffing_review=baselines.get(shift.pk)),
            created_by_id=actor_id, updated_by_id=actor_id,
        ))
    ScheduleReleaseItem.objects.bulk_create(items)
    return release


@transaction.atomic
def schedule_notification(*, release_id, trigger_code, channel_code, recipient_key, scheduled_at, actor_id=None):
    """按显式输入登记一条通知意图，同发布版本、触发、渠道和目标只登记一次。"""
    release = _get(
        ScheduleRelease.objects.select_for_update(), "release_id",
        pk=_record_id(release_id, "release_id"), status_code=ScheduleRelease.Status.PUBLISHED,
    )
    if release.items.filter(
        shift__changes__base_revision_no=F("shift_revision_no"), shift__changes__applied_at__isnull=False,
        shift__changes__after_snapshot__withdrawn_release_id__isnull=False,
    ).exists():
        raise ValidationError("发布内容已有撤销，请按最新排班通知。")
    trigger = _required_text(trigger_code, "trigger_code", 32)
    if trigger not in ScheduleNotification.Trigger.values:
        raise ValidationError({"trigger_code": "请选择支持的排班通知触发类型。"})
    channel = _required_text(channel_code, "channel_code", 32)
    recipient = _required_text(recipient_key, "recipient_key", 128)
    _validate_times(scheduled_at, None, "scheduled_at")
    digest = sha256(json.dumps([release.id, trigger, channel, recipient], ensure_ascii=False).encode("utf-8")).hexdigest()
    current = ScheduleNotification.objects.filter(notification_key=digest).first()
    if current is not None:
        if current.scheduled_at == scheduled_at:
            return current
        raise ValidationError({"scheduled_at": "该通知意图已按其他时刻登记。"})
    return ScheduleNotification.objects.create(
        release=release, notification_key=digest, trigger_code=trigger, channel_code=channel,
        recipient_key=recipient, scheduled_at=scheduled_at, created_by_id=actor_id, updated_by_id=actor_id,
    )


@transaction.atomic
def record_notification_result(
    *, notification_id, attempt_no, status_code, sent_at=None, external_message_key=None,
    last_error=None, actor_id=None,
):
    """登记实际回执或明确的替代结果，调用方提供裁剪后的错误摘要。"""
    notification = _get(
        ScheduleNotification.objects.select_for_update(), "notification_id",
        pk=_record_id(notification_id, "notification_id"),
    )
    if type(attempt_no) is not int or not 0 <= attempt_no <= 2**31 - 1:
        raise ValidationError({"attempt_no": "发送尝试序号无效。"})
    message_key = _optional_text(external_message_key, "external_message_key", 128)
    error = _optional_text(last_error, "last_error", 256)
    statuses = ScheduleNotification.Status
    if status_code == statuses.SENT:
        _validate_times(sent_at, None, "sent_at")
        if error or sent_at < notification.release.published_at or sent_at > timezone.now():
            raise ValidationError({"sent_at": "请填写发布后已实际发生的发送时刻。"})
    elif status_code == statuses.FAILED:
        if not error or sent_at is not None or message_key:
            raise ValidationError({"last_error": "发送失败须登记错误摘要，不得登记成功回执。"})
    elif status_code == statuses.SUPERSEDED:
        if sent_at is not None or message_key or error:
            raise ValidationError({"status_code": "替代状态不产生发送回执或新的失败。"})
        error = notification.last_error
    else:
        raise ValidationError({"status_code": "请选择已发送、失败或已替代。"})
    if (
        notification.attempt_count == attempt_no and notification.status_code == status_code
        and notification.sent_at == sent_at and notification.external_message_key == message_key
        and notification.last_error == error
    ):
        return notification
    if notification.status_code in (statuses.SENT, statuses.SUPERSEDED):
        raise ValidationError({"status_code": "该通知已结束，不能覆盖发送结果。"})
    expected = notification.attempt_count + (status_code != statuses.SUPERSEDED)
    if attempt_no != expected:
        raise ValidationError({"attempt_no": "通知尝试序号已变化，请按最新结果登记。"})
    notification.attempt_count = attempt_no
    notification.status_code = status_code
    notification.sent_at = sent_at
    notification.external_message_key = message_key
    notification.last_error = error
    notification.updated_by_id = actor_id
    notification.save(update_fields=(
        "attempt_count", "status_code", "sent_at", "external_message_key", "last_error", "updated_by", "updated_at",
    ))
    return notification

