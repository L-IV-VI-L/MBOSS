"""从可见班次复用时间和人员，逐日核对资格，整批写入独立草稿。"""
from datetime import date, timedelta
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .declaration import SHIFT_REQUIRED
from .models import Shift, ShiftChange
from .services.scheduling import (
    ShiftConflictError, _current_rows, _lock_shift, create_shift, get_shift_staffing_reviews, overlapping_shifts,
    validate_new_shift_period,
)
from .shift_candidates import PERSON_FIELDS, ShiftConflictResponse, covered_periods, planned_people, shift_crew_detail
from .workbench_params import day, request_key, room_link


RESOURCE = "pm.shift"
MAX_DAYS = 31
PRIVATE = {"Cache-Control": "private, no-store"}


def _range(first, last):
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    if first < today or last >= date.max or not 0 <= (last - first).days < MAX_DAYS:
        raise ValidationError("请选择今天起跨度不超过 31 天的日期。")


def _source(policy, pk, revision=None):
    shift = related(policy, RESOURCE, Shift.objects.select_related("project_room__project", "project_version"), pk=pk)
    if revision is not None:
        shift = _lock_shift(shift.pk)
        policy.require_object(RESOURCE, "view", shift)
    states = policy.read_fields(RESOURCE, "view", shift)
    if any(states.get(key) != "PLAIN" for key in (*SHIFT_REQUIRED, "id", "base_revision_no", "pending_change_id", "status_code")):
        raise PolicyDenied("field")
    if revision is not None and revision != shift.current_revision_no:
        raise ShiftConflictError("原排班已变更。")
    if shift.status_code == Shift.Status.CANCELLED or shift.changes.filter(review_status_code=ShiftChange.Review.PENDING).exists():
        raise ValidationError("已取消或待审核的班次不能复用。")

    room = room_link(policy, shift.project_room_id)
    rows = _current_rows(shift)
    crew = shift_crew_detail(policy, shift, rows=rows)
    # 不复制不可见人员、被隐藏的份额或不受创建表单支持的组合，避免静默少排。
    if not rows or len(rows) != len(crew):
        raise PolicyDenied("field")
    fields = {}
    for person, visible in zip(rows, crew):
        field = "control_id" if person["role_code"] == "CONTROL" else (
            "second_host_id" if "host_id" in fields else "host_id")
        if field in fields or visible.get(field) != person["employee_id"]:
            raise PolicyDenied("field")
        fields[field] = person["employee_id"]
        if person["performance_share"] is not None:
            share = field.removesuffix("_id") + "_share_percent"
            if states.get(share) != "PLAIN" or share not in visible:
                raise PolicyDenied("field")
            fields[share] = visible[share]
    if "host_id" not in fields:
        raise ValidationError("复用须有主播。")
    check_target(policy, RESOURCE, room.project.department_id, {**dict.fromkeys(SHIFT_REQUIRED), **fields})
    if get_shift_staffing_reviews([shift])[shift.pk]["status_code"] != "CLEAR":
        raise ShiftConflictError("原排班有待核对的任职变动。")
    return shift, room, crew, fields


def _times(shift, target):
    delta = target - shift.business_date
    zone = timezone.get_default_timezone()
    try:
        return timezone.localtime(shift.planned_start_at, zone) + delta, timezone.localtime(shift.planned_end_at, zone) + delta
    except OverflowError as exc:
        raise ValidationError("排班日期超出范围。") from exc


class ShiftRepeat(ShiftConflictResponse, ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "create", "post": "create"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, ("date_from", "date_to"))
        first, last = (day(request.query_params.get(key)) for key in ("date_from", "date_to"))
        _range(first, last)
        shift, room, crew, fields = _source(self.policy, pk)
        targets = [first + timedelta(days=index) for index in range((last - first).days + 1)]
        periods = [_times(shift, target) for target in targets]
        ids = {fields[key] for key in PERSON_FIELDS if key in fields}
        eligible = [True] * len(targets)
        for role in set(PERSON_FIELDS.values()):
            people = {fields[key] for key, kind in PERSON_FIELDS.items() if kind == role and key in fields}
            if people:
                groups = covered_periods(self.policy, room, periods, role=role, employee_ids=people)
                for index, available in enumerate(groups):
                    if not people.issubset(available):
                        eligible[index] = False
        busy = list(overlapping_shifts(periods[0][0], periods[-1][1]).filter(
            Q(project_room__room_id=room.room_id) | Q(participants__employee_id__in=ids)
        ).values_list("planned_start_at", "planned_end_at").distinct())
        days = []
        for index, (target, (start, end)) in enumerate(zip(targets, periods)):
            try:
                validate_new_shift_period(room, target, start, end)
            except ValidationError:
                eligible[index] = False
            state = "INELIGIBLE"
            if eligible[index]:
                state = "OCCUPIED" if any(a < end and b > start for a, b in busy) else "OK"
            days.append({"date": target, "state": state})
        return Response({"base_revision_no": shift.current_revision_no, "crew": crew, "days": days,
                         "planned_start_at": shift.planned_start_at, "planned_end_at": shift.planned_end_at,
                         "business_date": shift.business_date, "shift_code": shift.shift_code}, headers=PRIVATE)

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) != {"dates", "base_revision_no"}:
            raise ValidationError("请提交排班版本和目标日期。")
        dates = data["dates"]
        if not isinstance(dates, list) or not 1 <= len(dates) <= MAX_DAYS:
            raise ValidationError("请选择 1 至 31 个日期。")
        targets = sorted({day(value) for value in dates})
        if len(targets) != len(dates):
            raise ValidationError("同一日期只能选择一次。")
        _range(targets[0], targets[-1])
        key = request_key(request, "pm.shift.repeat")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            policy.require_action(RESOURCE, "create")
            shift, room, _, fields = _source(policy, pk, positive_id(data["base_revision_no"]))
            actor = policy.current_user()
            for target in targets:
                start, end = _times(shift, target)
                try:
                    validate_new_shift_period(room, target, start, end)
                    people = planned_people(policy, room, start, end, fields)
                except (ValidationError, PolicyDenied) as exc:
                    raise ShiftConflictError("所选时段不再可用。") from exc
                # 创建服务按房间、人员加锁，重查冲突并冻结目标日的任职与项目归属。
                row = create_shift(project_room_id=room.pk, shift_code=shift.shift_code, business_date=target,
                                   shift_key=sha256(f"{key}:{target}".encode()).hexdigest(),
                                   planned_start_at=start, planned_end_at=end, participants=people, actor_id=actor.pk)
                record_change(actor=actor, resource="pm.shift.action.create", action="policy.write", target=row)
        return Response(status=204, headers=PRIVATE)
