"""班次经营日报复用排班和两级经营原单的行与字段权限。"""

from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.urls import path
from rest_framework.response import Response
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import LiveSession, SessionMetric, Shift
from .schedule_release_api import can_read_room_name
from .services.business_days import active_live_sessions, scoped_live_sessions
from .services.metrics import with_current_session_metric
from .services.operating_analysis import MAX_FACTS
from .services.shift_operating import day_summary, shift_line
from .shift_candidates import page_shift_crews

SHIFT_FIELDS = ("project_room_id", "business_date", "shift_code", "status_code")
LIVE_FIELDS = (
    "planned_shift_id",
    "project_room_id",
    "business_date",
    "actual_start_at",
    "actual_end_at",
    "status_code",
)
METRIC_FIELDS = ("session_id", "interval_start_at", "interval_end_at", "status_code")


def plain(states, fields):
    return all(states.get(f) == "PLAIN" for f in fields)


def available(policy, shift):
    """按钮沿用当前班次的关联字段和来源动作；进入日报后再检查每张原单。"""
    try:
        policy.require_action("pm.live_session", "view")
        policy.require_action("pm.live_interval", "view")
        return plain(policy.read_fields("pm.shift", "view", shift), SHIFT_FIELDS)
    except PolicyDenied:
        return False


def serialized(row):
    return {key: format(value, "f") if isinstance(value, Decimal) else value for key, value in row.items()}


def scoped(policy, resource, query):
    return policy.scope(resource, "view").filter(query)


def bounded(query):
    rows = list(query[: MAX_FACTS + 1])
    if len(rows) > MAX_FACTS:
        raise ValidationError("本次业务日原单数量超过核对上限。")
    return rows


def department_owner(anchor):
    dept = (
        anchor.project_version.department_id
        if anchor.project_version_id
        else anchor.project_room.project.department_id
    )
    return Ownership(department_id=dept)


def whole_day_allowed(policy, anchor):
    owner = department_owner(anchor)
    try:
        return all(
            plain(policy.read_fields(code, "view", owner), fields)
            for code, fields in (
                ("pm.shift", SHIFT_FIELDS),
                ("pm.live_session", LIVE_FIELDS),
                ("pm.live_interval", METRIC_FIELDS),
            )
        )
    except PolicyDenied:
        return False


class ShiftOperatingDay(ResourceAPIView):
    """限定所选直播间与业务日；只有原单范围完整时才展示该房间的全天合计。"""

    resource_code = "pm.shift"
    action_map = {"get": "view"}

    @projected_list
    def get(self, request, pk):
        validate_query(request)
        policy = self.policy
        all_shifts = Shift.objects.select_related(
            "project_version", "project_room__project", "project_room__room"
        )
        anchor = related(policy, "pm.shift", all_shifts, pk=pk)
        if not available(policy, anchor):
            raise PolicyDenied("field")
        raw = all_shifts.filter(
            project_room=anchor.project_room,
            business_date=anchor.business_date,
            shift_code__in=Shift.Code.values,
        )
        shifts = [
            s
            for s in bounded(scoped(policy, "pm.shift", raw).order_by("planned_start_at", "pk"))
            if plain(policy.read_fields("pm.shift", "view", s), SHIFT_FIELDS)
        ]
        ids = {s.pk for s in shifts}
        total_allowed = whole_day_allowed(policy, anchor) and len(shifts) == raw.count()
        # 归入错误业务日、未归班及正在核对的原单不能使部分金额看成全天总额。
        whole = scoped_live_sessions(
            anchor.project_room.project, anchor.business_date, anchor.business_date
        ).filter(project_room=anchor.project_room)
        linked = active_live_sessions(LiveSession.objects.filter(planned_shift_id__in=ids))
        live = LiveSession.objects.select_related("project_version", "project_room__project").filter(
            Q(pk__in=linked.values("pk")) | Q(pk__in=whole.values("pk"))
        )
        if not total_allowed:
            live = live.filter(planned_shift_id__in=ids)
        selected = bounded(scoped(policy, "pm.live_session", live))
        by_shift = defaultdict(list)
        unassigned = False
        for session in selected:
            if not plain(policy.read_fields("pm.live_session", "view", session), LIVE_FIELDS):
                raise PolicyDenied("field")
            if session.planned_shift_id in ids:
                by_shift[session.planned_shift_id].append(session)
            else:
                unassigned = True
        # 每班分别核对归属，不能以其他班次或其他角色的金额字段补权。
        facts = with_current_session_metric(
            SessionMetric.objects.filter(session_id__in=[s.pk for s in selected])
        )
        by_session = defaultdict(list)
        rights = {}
        for metric in bounded(
            scoped(
                policy,
                "pm.live_interval",
                facts.select_related("session__project_version", "session__project_room__project"),
            )
        ):
            states = policy.read_fields("pm.live_interval", "view", metric)
            if not plain(states, METRIC_FIELDS):
                raise PolicyDenied("field")
            by_session[metric.session_id].append(metric)
            rights[metric.pk] = states
        if total_allowed and (len(selected) != live.count() or len(rights) != facts.count()):
            total_allowed = False
        session_counts = dict(linked.order_by().values_list("planned_shift_id").annotate(n=Count("pk")))
        metric_counts = dict(facts.order_by().values_list("session__planned_shift_id").annotate(n=Count("pk")))
        crews = page_shift_crews(policy, shifts)
        lines = []
        windows = []
        for shift in shifts:
            sessions = by_shift[shift.pk]
            records = [m for s in sessions for m in by_session[s.pk]]
            complete = len(sessions) == session_counts.get(shift.pk, 0) and len(records) == metric_counts.get(
                shift.pk, 0
            )
            states = [rights[m.pk] for m in records]
            if not states and total_allowed:
                try:
                    states.append(policy.read_fields("pm.live_interval", "view", department_owner(shift)))
                except PolicyDenied:
                    pass
            can_gmv = bool(states) and all(state.get("gmv") == "PLAIN" for state in states)
            can_spend = bool(states) and all(state.get("ad_spend") == "PLAIN" for state in states)
            line = shift_line(shift, sessions, by_session, can_gmv, can_spend, complete)
            line["crew"] = crews.get(shift.pk, [])
            lines.append(line)
            windows.extend((s.actual_start_at, s.actual_end_at) for s in sessions if s.actual_end_at)
        summary = day_summary(lines, windows, unassigned) if total_allowed else None
        result = Response(
            {
                "business_date": anchor.business_date,
                "project_room_id": anchor.project_room_id,
                "results": [serialized(row) for row in lines],
                "day_total": serialized(summary) if summary else None,
            }
        )
        if can_read_room_name(policy, anchor.project_room):
            result.data["room_name"] = anchor.project_room.room.name
        # 可从日报带入异常单，项目归属须同时获准读直播间关系与项目原单。
        try:
            room_fields = policy.read_fields("pm.project_room", "view", anchor.project_room)
            policy.require_object("pm.project", "view", anchor.project_room.project)
            if room_fields.get("project_id") == "PLAIN":
                result.data["project_id"] = anchor.project_room.project_id
        except PolicyDenied:
            pass
        result["Cache-Control"] = "private, no-store"
        return result


urlpatterns = [path("shifts/<int:pk>/operating-day/", ShiftOperatingDay.as_view())]
