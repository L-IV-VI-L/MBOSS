"""周排期的时间模板、空白草稿与按角色合并，不复制旧班人员。"""
from datetime import datetime, time, timedelta
from hashlib import sha256
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from ..schedule_models import Shift, ShiftTimeTemplate
from .operations import _locked_room
from .scheduling import (
    ShiftConflictError, _current_rows, _parse_participants, create_shift, revise_shift, validate_new_shift_period,
)


def clean_segments(values):
    """钟点精确到分钟，结束早于开始表示次日结束。"""
    if not isinstance(values, list) or not values:
        raise ValidationError("至少添加一个时间段。")
    for pair in values:
        if not isinstance(pair, dict) or set(pair) != {"start", "end"}:
            raise ValidationError("每段只允许起止时间。")
        for value in pair.values():
            if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValidationError("请输入有效的小时和分钟。")
        if pair["start"] == pair["end"]:
            raise ValidationError("起止时间不能相同。")
    result = sorted(values, key=lambda pair: pair["start"])
    for previous, current in zip(result, result[1:]):
        if previous["end"] < previous["start"] or current["start"] < previous["end"]:
            raise ValidationError("添加的时间段不能互相重叠。")
    return result


@transaction.atomic
def save_template(room_id, name, segments, actor_id):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise ValidationError("模板名称须为 1 至 64 个字。")
    room = _locked_room(room_id)
    segments = clean_segments(segments)
    item, created = ShiftTimeTemplate.objects.get_or_create(
        project_room=room, name=name.strip(),
        defaults={"segments": segments, "created_by_id": actor_id, "updated_by_id": actor_id},
    )
    if item.segments != segments:
        raise ShiftConflictError("已有同名模板。")
    return item, created


@transaction.atomic
def create_slots(room_id, dates, segments, visible, key, actor_id, *, template_id=None):
    """手动添加和套用模板共用建班事务。相同时段保留原安排，部分重叠整批回滚。"""
    room = _locked_room(room_id)
    segments = clean_segments(segments)
    existing = set(visible.filter(project_room=room, business_date__in=dates).exclude(
        status_code=Shift.Status.CANCELLED,
    ).values_list("planned_start_at", "planned_end_at"))
    zone = timezone.get_default_timezone()
    created = []
    for target in dates:
        for pair in segments:
            start = datetime.combine(target, time.fromisoformat(pair["start"]), tzinfo=zone)
            end = datetime.combine(target, time.fromisoformat(pair["end"]), tzinfo=zone)
            if end < start:
                end += timedelta(days=1)
            if (start, end) in existing:
                continue
            validate_new_shift_period(room, target, start, end)
            shift_key = sha256(f"{key}:{template_id}:{start}:{end}".encode()).hexdigest()
            if Shift.objects.filter(shift_key=shift_key).exists():
                raise ShiftConflictError("重试的时段已发生变化，请刷新。")
            created.append(create_shift(
                project_room_id=room.pk, shift_key=shift_key, shift_code=Shift.CUSTOM,
                business_date=target, planned_start_at=start, planned_end_at=end,
                participants=[], empty_slot=True, actor_id=actor_id,
            ))
    return created, len(dates) * len(segments) - len(created)


def assign_draft(shift, revision, roles, people, actor_id):
    """调用方持有行锁。未勾选的角色完全沿用当前版本，包括成员关联和计划份额。"""
    if (shift.current_revision_no != revision or shift.status_code != Shift.Status.DRAFT
            or shift.pending_change_id is not None or shift.business_date < timezone.localdate()):
        raise ShiftConflictError("请刷新并选择今天或未来、未进入审核的草稿。")
    previous = _current_rows(shift)
    remaining = [row for row in previous if row["role_code"] not in roles]
    old = {(p["employee_id"], p["role_code"]): p for p in previous}
    for person in people:
        match = old.get((person["employee_id"], person["role_code"]))
        if match:
            person["member_id"] = match["member_id"]
        if person["role_code"] == "CONTROL":
            person["display_order"] = match["display_order"] if match else 2
    merged = remaining + people
    staff = [p["employee_id"] for p in merged if p["role_code"] in ("HOST", "CONTROL")]
    if len(set(staff)) != len(staff):
        raise ValidationError("同一时段主播和场控不可重复。")
    if (_parse_participants(merged) if merged else []) == previous:
        return False
    revise_shift(shift_id=shift.pk, base_revision_no=revision, participants=merged,
                 reason="周排期安排草稿人员", allow_empty_draft=True, actor_id=actor_id)
    return True
