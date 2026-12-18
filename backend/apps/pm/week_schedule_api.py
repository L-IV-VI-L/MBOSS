"""周排期沿用原排班的项目范围、人员字段、审核、发布和审计规则。"""
from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, projected_list
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .declaration import SHIFT_REQUIRED
from . import shift_replacement
from .schedule_models import ScheduleReleaseItem, Shift, ShiftParticipant, ShiftTimeTemplate
from .schedule_release_api import CHANGE, REVIEW, SHIFT_FIELDS, shift_sources
from .schedule_release_declaration import RESOURCE as RELEASE
from .services.operations import _locked_room
from .services.scheduling import ShiftConflictError, with_execution, withdraw_publication, withdrawal_mode
from .services.week_schedule import assign_draft, create_slots, save_template
from .shift_candidates import (
    ShiftConflictResponse, covered_periods, employee_option, page_shift_crews, planned_people, require_staff_fields,
)
from .shift_staffing_api import EDIT_FIELDS, staffing_statuses
from .workbench_commands import annotated
from .workbench_params import day, request_key, room_link


RESOURCE = "pm.shift"
PRIVATE = {"Cache-Control": "private, no-store"}
ROLE_KEYS = {
    "HOST": ("host_id", "second_host_id", "host_share_percent", "second_host_share_percent"),
    "CONTROL": ("control_id",),
}


def _room(policy, value):
    link = room_link(policy, value)
    policy.require_query_fields("pm.project_room", "view", ("id", "project_id"))
    check_target(policy, RESOURCE, link.project.department_id, dict.fromkeys(SHIFT_REQUIRED))
    return link


def _query_room(policy, request):
    raw = request.query_params.get("project_room_id", "")
    if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
        raise ValidationError("请选择项目直播间。")
    return _room(policy, positive_id(int(raw)))


def _body(request, *fields):
    validate_query(request)
    data = request.data
    if not isinstance(data, dict) or set(data) != {"project_room_id", *fields}:
        raise ValidationError("请检查排期内容。")
    return data


def _audit(actor, action, target):
    record_change(actor=actor, resource=f"{RESOURCE}.action.{action}", action="policy.write", target=target)


class TemplatePage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_room_id")


class TimeTemplates(ShiftConflictResponse, ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "create", "post": "create"}

    @projected_list
    def get(self, request):
        link = _query_room(self.policy, request)
        rows = ShiftTimeTemplate.objects.filter(project_room=link).order_by("-pk").values("id", "name", "segments")
        page = TemplatePage()
        response = page.get_paginated_response(page.paginate_queryset(rows, request))
        response["Cache-Control"] = PRIVATE["Cache-Control"]
        return response

    def post(self, request):
        data = _body(request, "name", "segments")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            link = _room(policy, data["project_room_id"])
            actor = policy.current_user()
            item, created = save_template(link.pk, data["name"], data["segments"], actor.pk)
            if created:
                _audit(actor, "create", item)
        return Response({"id": item.pk}, headers=PRIVATE)


def _add_slots(policy, link, dates, segments, key, *, template_id=None):
    """在控制事务内按可见范围去重，每个新增的空白草稿单独记审计。"""
    visible = shift_sources(policy, link.project, dates[0], dates[-1])
    actor = policy.current_user()
    created, skipped = create_slots(link.pk, dates, segments, visible, key, actor.pk, template_id=template_id)
    for row in created:
        _audit(actor, "create", row)
    return Response({"created": len(created), "skipped": skipped}, headers=PRIVATE)


class AddTimeSlots(ShiftConflictResponse, ResourceAPIView):
    """直接给当前房间某天增加时段，无需新建或选择模板。"""
    resource_code = RESOURCE
    action_map = {"post": "create"}

    def post(self, request):
        data = _body(request, "business_date", "segments")
        target = day(data["business_date"])
        if not timezone.localdate() <= target < date.max:
            raise ValidationError("请选择今天或之后的排期日期。")
        key = request_key(request, "pm.shift.add_slots")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            link = _room(policy, data["project_room_id"])
            return _add_slots(policy, link, [target], data["segments"], key)


class ApplyTemplate(ShiftConflictResponse, ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "create"}

    def post(self, request):
        data = _body(request, "template_id", "dates")
        raw = data["dates"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 31:
            raise ValidationError("请选择目标日期。")
        dates = sorted({day(value) for value in raw})
        if len(dates) != len(raw) or (dates[-1] - dates[0]).days >= 31 or dates[-1] == date.max:
            raise ValidationError("日期重复或超出排期范围。")
        key = request_key(request, "pm.shift.apply_template")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            link = _room(policy, data["project_room_id"])
            item = ShiftTimeTemplate.objects.filter(pk=positive_id(data["template_id"]), project_room=link).first()
            if not item:
                raise PolicyDenied()
            return _add_slots(policy, link, dates, item.segments, key, template_id=item.pk)


def _roles(policy, shift, crew, expected):
    """不得覆盖不可见的人员。编辑既要有当前班次调整权，又要有相应人员字段写权。"""
    if (shift.status_code != Shift.Status.DRAFT or shift.pending_change_id
            or shift.business_date < timezone.localdate() or len(crew) != expected):
        return []
    try:
        policy.require_write_fields(RESOURCE, "edit", shift, EDIT_FIELDS)
        fields = policy.read_fields(RESOURCE, "view", shift)
    except PolicyDenied:
        return []
    permitted = []
    for role, keys in ROLE_KEYS.items():
        if any(fields.get(k) != "PLAIN" for k in keys):
            continue
        try:
            check_target(policy, RESOURCE, shift.project_room.project.department_id, dict.fromkeys(keys))
        except PolicyDenied:
            continue
        permitted.append(role)
    return permitted


def _people_counts(shifts):
    return dict(ShiftParticipant.objects.filter(shift_id__in=[s.pk for s in shifts],
                role_code__in=ROLE_KEYS).values("shift_id").annotate(total=Count("pk")).values_list("shift_id", "total"))


def _choices(policy, room, shifts, roles):
    choices = {row.pk: {} for row in shifts}
    for role in ROLE_KEYS:
        targets = [row for row in shifts if role in roles[row.pk]]
        periods = [(s.planned_start_at, s.planned_end_at) for s in targets]
        windows = covered_periods(policy, room, periods, role=role, employee_ids=None)
        options = {}
        for shift, window in zip(targets, windows):
            result = []
            for jobs in window.values():
                key = tuple(job.pk for job in jobs)
                if key not in options:
                    options[key] = employee_option(policy, jobs)
                result.append(options[key])
            choices[shift.pk][role] = result
    return choices


def _published(shifts):
    """批量取每班当前修订最近一次的发布，供通知和撤销共同核对。"""
    items = ScheduleReleaseItem.objects.filter(
        shift_id__in=[s.pk for s in shifts if s.status_code == Shift.Status.PUBLISHED],
        shift_revision_no=F("shift__current_revision_no"), release__status_code="PUBLISHED",
    ).select_related("release__project").order_by("-release_id")
    current = {}
    for item in items:
        current.setdefault(item.shift_id, item)
    return current


def _visible_hosts(item, crew):
    if not item:
        return False
    hosts = {p["employee_id"] for p in item.published_snapshot.get("participants", []) if p["role_code"] == "HOST"}
    visible = {p.get("host_id") or p.get("second_host_id") for p in crew}
    return bool(hosts) and hosts.issubset(visible)


def _require_withdrawal(policy, shift, item):
    """撤销须同时具备班次取消权和原发布范围的重发权，按冻结归属校验。"""
    policy.require_write_fields(RESOURCE, "cancel", shift, ("base_revision_no", "change_reason"))
    policy.require_write_fields(RELEASE, "republish", item.release, CHANGE)
    fields = policy.read_fields(RELEASE, "view", item.release)
    if any(fields.get(key) != "PLAIN" for key in ("id", *REVIEW)):
        raise PolicyDenied("field")


class CalendarPage(TemplatePage):
    allowed_query_params = (*TemplatePage.allowed_query_params, "date_from", "date_to")


class Calendar(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        params = request.query_params
        first, last = day(params.get("date_from")), day(params.get("date_to"))
        if not 0 <= (last - first).days < 31:
            raise ValidationError("排期只支持按周或按月查看。")
        room = _query_room(self.policy, request)
        require_staff_fields(self.policy)
        self.policy.require_query_fields(RESOURCE, "view", ("pending_change_id",))
        rows = shift_sources(self.policy, room.project, first, last).filter(project_room=room).exclude(
            status_code=Shift.Status.CANCELLED,
        ).select_related("project_room__project", "project_version").order_by("planned_start_at", "pk")
        page = CalendarPage()
        shifts = page.paginate_queryset(annotated(with_execution(rows), "shift"), request)
        staff = page_shift_crews(self.policy, shifts)
        published = _published(shifts)
        counts = _people_counts(shifts)
        roles = {s.pk: _roles(self.policy, s, staff.get(s.pk, []), counts.get(s.pk, 0)) for s in shifts}
        choices = _choices(self.policy, room, shifts, roles)
        issues = staffing_statuses(self.policy, shifts, publishing=True)
        values = []
        for shift in shifts:
            fields = self.policy.read_fields(RESOURCE, "view", shift)
            if any(fields.get(k) != "PLAIN" for k in (*SHIFT_FIELDS, "pending_change_id")):
                raise PolicyDenied("field")
            item = {k: getattr(shift, k) for k in SHIFT_FIELDS if k != "base_revision_no"}
            removable = shift.status_code == Shift.Status.DRAFT and not shift.pending_change_id
            try:
                self.policy.require_write_fields(RESOURCE, "cancel", shift, ("base_revision_no", "change_reason"))
            except PolicyDenied:
                removable = False
            current = published.get(shift.pk)
            if current and not shift.pending_change_id:
                if not shift.has_live and shift_replacement.can_request(shift):
                    try:
                        shift_replacement.require_publish(self.policy, shift)
                        item["can_replace"] = bool(shift_replacement.fields_for(self.policy, shift))
                    except PolicyDenied:
                        pass
                try:
                    _require_withdrawal(self.policy, shift, current)
                except PolicyDenied:
                    pass
                else:
                    mode = withdrawal_mode(shift)
                    if mode:
                        item["withdrawal"] = {"release_id": current.release_id, "mode": mode}
            crew = staff.get(shift.pk, [])
            item.update(base_revision_no=shift.current_revision_no, crew=crew,
                        notice_ready=_visible_hosts(current, crew) and not shift.pending_change_id and shift.pk not in issues,
                        pending=bool(shift.pending_change_id), staffing_status=issues.get(shift.pk),
                        choices=choices[shift.pk], removable=removable and shift.business_date >= timezone.localdate())
            values.append(item)
        response = page.get_paginated_response(values)
        response["Cache-Control"] = PRIVATE["Cache-Control"]
        return response


class WithdrawPublication(ShiftConflictResponse, ResourceAPIView):
    """只能撤销点击的班次及版本，不能通过请求指定其他批次的内容。"""
    resource_code = RESOURCE
    action_map = {"post": "cancel"}

    def post(self, request, pk):
        data = _body(request, "base_revision_no", "release_id", "change_reason")
        base = positive_id(data["base_revision_no"])
        release_id = positive_id(data["release_id"])
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            link = _room(policy, data["project_room_id"])
            _locked_room(link.pk)
            query = Shift.objects.filter(project_room=link).select_related("project_room__project", "project_version")
            shift = policy.scope(RESOURCE, "view").filter(query).filter(pk=positive_id(pk)).first()
            if not shift:
                raise PolicyDenied()
            fields = policy.read_fields(RESOURCE, "view", shift)
            if any(fields.get(k) != "PLAIN" for k in (*SHIFT_FIELDS, "pending_change_id")):
                raise PolicyDenied("field")
            current = _published([shift]).get(shift.pk)
            if not current or current.release_id != release_id or shift.current_revision_no != base:
                raise ShiftConflictError("该时段的发布版本已变化。")
            _require_withdrawal(policy, shift, current)
            actor = policy.current_user()
            change = withdraw_publication(shift_id=shift.pk, release_id=release_id, base_revision_no=base,
                                          reason=data["change_reason"], actor_id=actor.pk)
            _audit(actor, "cancel", shift)
        return Response({"pending": change.applied_at is None}, headers=PRIVATE)


def _parse_patch(item):
    if not isinstance(item, dict) or set(item) - {"id", "base_revision_no", "hosts", "control_id"}:
        raise ValidationError("无效的人员安排。")
    roles, fields = set(), {}
    if "hosts" in item:
        roles.add("HOST")
        hosts = item["hosts"]
        if not isinstance(hosts, list) or len(hosts) > 2:
            raise ValidationError("同一时段最多两名主播。")
        for prefix, host in zip(("host", "second_host"), hosts):
            if not isinstance(host, dict) or set(host) - {"employee_id", "share_percent"}:
                raise ValidationError("主播或计划份额无效。")
            fields[prefix + "_id"] = positive_id(host.get("employee_id"))
            if "share_percent" in host:
                fields[prefix + "_share_percent"] = host["share_percent"]
    if "control_id" in item:
        roles.add("CONTROL")
        if item["control_id"] is not None:
            fields["control_id"] = positive_id(item["control_id"])
    if not roles:
        raise ValidationError("请选择要调整的角色。")
    return positive_id(item.get("id")), (positive_id(item.get("base_revision_no")), roles, fields)


class AssignCrew(ShiftConflictResponse, ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "edit"}

    def post(self, request):
        data = _body(request, "items")
        items = data["items"]
        if not isinstance(items, list) or not items:
            raise ValidationError("请选择草稿。")
        edits = dict(_parse_patch(item) for item in items)
        if len(edits) != len(items):
            raise ValidationError("时段重复。")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            policy.require_action(RESOURCE, "edit")
            room = _room(policy, data["project_room_id"])
            require_staff_fields(policy)
            _locked_room(room.pk)
            rows = Shift.objects.select_for_update().filter(pk__in=edits, project_room=room).select_related(
                "project_room__project", "project_version",
            ).order_by("pk")
            shifts = list(annotated(policy.scope(RESOURCE, "view").filter(rows), "shift"))
            if len(shifts) != len(edits):
                raise PolicyDenied()
            actor = policy.current_user()
            staff = page_shift_crews(policy, shifts)
            counts = _people_counts(shifts)
            changed = 0
            for row in shifts:
                revision, roles, fields = edits[row.pk]
                states = policy.read_fields(RESOURCE, "view", row)
                if any(states.get(k) != "PLAIN" for k in (*SHIFT_FIELDS, "pending_change_id")):
                    raise PolicyDenied("field")
                if row.current_revision_no != revision:
                    raise ShiftConflictError("排班版本已变化。")
                if not roles.issubset(_roles(policy, row, staff.get(row.pk, []), counts.get(row.pk, 0))):
                    raise PolicyDenied("field")
                people = planned_people(policy, room, row.planned_start_at, row.planned_end_at, fields)
                if assign_draft(row, revision, roles, people, actor.pk):
                    _audit(actor, "edit", row)
                    changed += 1
        return Response({"changed": changed}, headers=PRIVATE)


class ReplaceAndPublish(ShiftConflictResponse, ResourceAPIView):
    """仅允许更换单一岗位，在独立复核通过时重新发布该时段。"""
    resource_code = RESOURCE
    action_map = {"post": "replace_person"}

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        required = set(shift_replacement.REQUIRED)
        if (not isinstance(data, dict) or not required <= data.keys()
                or len(data) != len(required) + 1 or not (data.keys() - required) <= set(shift_replacement.PERSON_FIELDS)):
            raise ValidationError("请核对本次换人信息。")
        with control_transaction():
            policy = for_user(request.user)
            row = policy.scope(RESOURCE, "view").filter(Shift.objects.all()).filter(pk=pk).first()
            if not row:
                raise PolicyDenied()
            change = shift_replacement.submit_replacement(policy, row, data, request.user.pk, publish_after_review=True)
            _audit(request.user, "replace_person", change)
        return Response(status=204)


urlpatterns = [
    path("<int:pk>/replace-and-publish/", ReplaceAndPublish.as_view()),
    path("<int:pk>/withdraw-publication/", WithdrawPublication.as_view()),
    path("time-slots/", AddTimeSlots.as_view()),
    path("time-templates/", TimeTemplates.as_view()),
    path("time-templates/apply/", ApplyTemplate.as_view()),
    path("calendar/", Calendar.as_view()),
    path("crew/", AssignCrew.as_view()),
]
