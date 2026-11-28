"""运营在正式工作台核对班次和人员、发布排班并查看冻结的各版计划。"""
from collections import defaultdict
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Subquery
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.declarations import Ownership
from .models import Project, ProjectRoom, ScheduleRelease, ScheduleReleaseItem, Shift, ShiftChange, ShiftParticipant
from .schedule_release_declaration import CREATE, RESOURCE
from .services.scheduling import release_schedule
from .shift_candidates import crew_name, project_crew, require_staff_fields, shift_crew_detail
from .workbench_params import day, request_key


CHANGE = ("date_from", "date_to", "shift_revisions")
COMMANDS = {"republish": (CHANGE, ("publish_note",))}
REVIEW = ("project_id", "date_from", "date_to", "shift_revisions", "revision_no")
SHIFT_FIELDS = ("id", "project_room_id", "business_date", "shift_code", "planned_start_at", "planned_end_at",
                "status_code", "base_revision_no")
HEADER = ("id", "project_id", "date_from", "date_to", "revision_no", "published_at", "publish_note")


def batches():
    """按同一批次编号标记最新版，列表和明细保留旧版。"""
    latest = ScheduleRelease.objects.filter(release_code=OuterRef("release_code")).order_by("-revision_no")
    return ScheduleRelease.objects.select_related("project").annotate(latest_id=Subquery(latest.values("id")[:1]))


def date_range(data):
    first, last = day(data.get("date_from")), day(data.get("date_to"))
    if not 0 <= (last - first).days <= 6:
        raise ValidationError("一次发布限一至七个连续业务日。")
    return first, last


def shift_sources(policy, project, first, last):
    """按用户可读的项目、房间和班次取交集，限制用于筛选和复核的来源字段。"""
    policy.require_query_fields("pm.shift", "view", SHIFT_FIELDS)
    policy.require_query_fields("pm.project_room", "view", ("id", "project_id"))
    links = policy.scope("pm.project_room", "view").filter(ProjectRoom.objects.filter(project=project))
    rows = Shift.objects.filter(project_room_id__in=links.values("pk"), business_date__range=(first, last))
    return policy.scope("pm.shift", "view").filter(rows)


def can_read_room_name(policy, link):
    """关联和房间字典均可读时才展示名称。"""
    try:
        if policy.read_fields("pm.project_room", "view", link)["room_id"] == "PLAIN":
            return policy.read_fields("pm.room", "view", link.room)["name"] == "PLAIN"
    except PolicyDenied:
        pass
    return False


def release_header(policy, row):
    values = {field: getattr(row, field) for field in HEADER}
    fields = policy.read_fields(RESOURCE, "view", row)
    if fields["project_id"] == fields["project_name"] == "PLAIN":
        try:
            if row.published_department_id:
                owner = Ownership(department_id=row.published_department_id)
                if policy.read_fields("pm.project", "view", owner)["name"]=="PLAIN":
                    snapshot = row.items.order_by("pk").values_list("published_snapshot", flat=True).first() or {}
                    if snapshot.get("project_name"):
                        values["project_name"] = snapshot["project_name"]
            else:
                values["project_name"] = policy.project("pm.project", "view", row.project, {"name": row.project.name}).get("name")
        except PolicyDenied:
            pass
    return policy.project(RESOURCE, "view", row, values)


def publish(policy, project, data, code, base=0):
    """锁内重新验证提交的班次和基线，用既有发布服务保存同一批次的版本快照。"""
    first, last = date_range(data)
    entries = data["shift_revisions"]
    if not isinstance(entries, list) or not entries:
        raise ValidationError("请至少选择一个班次。")
    revisions = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"id", "revision_no"}:
            raise ValidationError("班次及版本格式无效。")
        pk = positive_id(entry["id"])
        if pk in revisions:
            raise ValidationError("同一班次不能重复选择。")
        revisions[pk] = positive_id(entry["revision_no"])
    scoped = shift_sources(policy, project, first, last)
    if scoped.filter(pk__in=revisions).count() != len(revisions):
        raise PolicyDenied()
    return release_schedule(project_id=project.pk, release_code=code, date_from=first, date_to=last,
                            shift_revisions=revisions, base_revision_no=base, publish_note=data.get("publish_note"),
                            actor_id=policy.current_user().pk)


class ReleaseList(BusinessListView):
    resource_code = RESOURCE
    ordering = ("-pk",)
    writable_fields, required_fields = (*CREATE, "publish_note"), CREATE

    def queryset(self):
        return batches()

    def present(self, row):
        result = release_header(self.policy, row)
        states = self.policy.read_fields(RESOURCE, "view", row)
        if all(states[key] == "PLAIN" for key in REVIEW):
            actions = command_projection(self.policy, RESOURCE, row, COMMANDS, available=lambda _: row.pk == row.latest_id)
            actions["actions"].insert(0, "detail")
            result.update(actions)
        return result

    def create(self, context, data):
        project = related(context, "pm.project", Project.objects.select_for_update(), pk=positive_id(data["project_id"]))
        check_target(context, RESOURCE, project.department_id, data)
        return publish(context, project, data, request_key(self.request, RESOURCE))


class Republish(RowCommand):
    resource_code = RESOURCE
    specs = COMMANDS
    lock_row_first = False

    def get_queryset(self):
        return batches()

    def apply(self, context, row, data):
        project = related(context, "pm.project", Project.objects.select_for_update(), pk=row.project_id)
        row.project = project
        context.require_write_fields(RESOURCE, self.action, row, data.keys())
        fields = context.read_fields(RESOURCE, "view", row)
        if not all(fields[key] == "PLAIN" for key in REVIEW):
            raise PolicyDenied("field")
        return publish(context, project, data, row.release_code, row.revision_no)


def published_crew(policy, owner, snapshot):
    """按发布时的项目与任职部门读冻结名单；旧版缺少任职归属时仅允许全范围员工读取。"""
    try:
        require_staff_fields(policy)
        policy.require_object("pm.member", "view", owner)
    except PolicyDenied:
        return []
    proofs = {(p["employee_id"], p["role_code"], p.get("member_id")): p
              for p in (snapshot.get("staffing_review") or {}).get("participants", [])}

    def name_for(person):
        proof = proofs.get((person["employee_id"], person["role_code"], person.get("member_id")))
        segments = proof.get("assignments", [proof]) if proof else [{}]
        owners = [Ownership(department_id=department) for department in dict.fromkeys(s.get("department_id") for s in segments)]
        try:
            return crew_name(policy, owners, person.get("employee_name"))
        except PolicyDenied:
            return None

    return project_crew(policy, owner, snapshot.get("participants") or [], name_for)


class ReleaseDetail(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request)
        row = related(self.policy, RESOURCE, batches(), pk=pk)
        result = release_header(self.policy, row)
        states = self.policy.read_fields(RESOURCE, "view", row)
        if all(states[key] == "PLAIN" for key in REVIEW):
            # 发布清单及其明细都以发布时所属部门鉴权，转部门后旧部门仍可按原范围回看。
            owner = Ownership(department_id=row.published_department_id or row.project.department_id)
            self.policy.require_object("pm.project", "view", owner)
            self.policy.require_query_fields("pm.project_room", "view", ("id", "project_id"))
            room_fields = self.policy.read_fields("pm.project_room", "view", owner)
            if room_fields["id"] != "PLAIN" or room_fields["project_id"] != "PLAIN":
                raise PolicyDenied("field")
            shift_fields = self.policy.read_fields("pm.shift", "view", owner)
            crew_visible = all(shift_fields[key] == "PLAIN" for key in ("project_room_id", "planned_start_at", "planned_end_at"))
            entries = row.items.select_related("shift__project_room__room").order_by("pk")
            lines = []
            for item in entries:
                snap = item.published_snapshot
                val = {key: snap.get(key) for key in SHIFT_FIELDS if key not in ("id", "base_revision_no")}
                val.update(id=item.shift_id, base_revision_no=item.shift_revision_no)
                visible = self.policy.project("pm.shift", "view", owner, val)
                if crew_visible:
                    crew = published_crew(self.policy, owner, snap)
                    if crew:
                        visible["release_crew"] = crew
                if "project_room_id" in visible and room_fields["room_id"]=="PLAIN":
                    try:
                        if self.policy.read_fields("pm.room","view",item.shift.project_room.room)["name"]=="PLAIN":
                            visible["room_name"] = snap.get("room_name")
                    except PolicyDenied:
                        pass
                lines.append(visible)
            result["sections"] = [{"title": "发布时的班次", "rows": lines}]
        return Response(result)


class OptionPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_id", "date_from", "date_to")


class ReleaseOptions(ResourceAPIView):
    """首次及重新发布分别要求相应动作，可逐页核对所选天数内的班次。"""
    resource_code = RESOURCE

    @report_snapshot()
    def get(self, request, pk=None):
        params = request.query_params
        validate_query(request, OptionPage.allowed_query_params)
        raw = params.get("project_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请选择项目。")
        project = related(self.policy, "pm.project", Project.objects.all(), pk=positive_id(int(raw)))
        if pk is None:
            check_target(self.policy, RESOURCE, project.department_id, dict.fromkeys(CREATE))
        else:
            row = related(self.policy, RESOURCE, batches(), pk=pk)
            self.policy.require_write_fields(RESOURCE, self.action, row, CHANGE)
            fields = self.policy.read_fields(RESOURCE, "view", row)
            if any(fields[key] != "PLAIN" for key in REVIEW) or row.project_id != project.pk:
                raise PolicyDenied("field")
            if row.pk != row.latest_id:
                raise ValidationError("请选择最新发布版本。")
        first, last = date_range(params)
        rows = shift_sources(self.policy, project, first, last)
        pending = ShiftChange.objects.filter(shift_id=OuterRef("pk"), review_status_code=ShiftChange.Review.PENDING)
        past = ScheduleReleaseItem.objects.filter(shift_id=OuterRef("pk"), release__status_code=ScheduleRelease.Status.PUBLISHED)
        self.policy.require_query_fields("pm.shift", "view", ("pending_change_id",))
        rows = rows.annotate(pending=Exists(pending), published=Exists(past)).filter(pending=False).exclude(
            status_code=Shift.Status.CANCELLED, published=False).order_by("business_date", "planned_start_at", "pk")
        page = OptionPage()
        shifts = page.paginate_queryset(rows.select_related("project_room__room", "project_room__project"), request)
        people = defaultdict(list)
        for person in ShiftParticipant.objects.filter(shift_id__in=[shift.pk for shift in shifts]).order_by(
            "shift_id", "display_order", "employee_id", "role_code"
        ).values("shift_id", "employee_id", "role_code", "performance_share"):
            people[person["shift_id"]].append(person)
        names, staff, values = {}, {}, []
        for shift in shifts:
            item = {key: getattr(shift, key) for key in SHIFT_FIELDS if key != "base_revision_no"}
            item["base_revision_no"] = shift.current_revision_no
            if shift.project_room_id not in names:
                link = shift.project_room
                names[link.pk] = link.room.name if can_read_room_name(self.policy, link) else None
            if names[shift.project_room_id]:
                item["room_name"] = names[shift.project_room_id]
            crew = shift_crew_detail(self.policy, shift, rows=people[shift.pk], staff_cache=staff)
            if crew:
                item["release_crew"] = crew
            values.append(item)
        return page.get_paginated_response(values)


urlpatterns = [
    path("schedule-releases/", ReleaseList.as_view()),
    path("schedule-releases/options/", ReleaseOptions.as_view(action_map={"get":"create"})),
    path("schedule-releases/<int:pk>/", ReleaseDetail.as_view()),
    path("schedule-releases/<int:pk>/republish/", Republish.as_view(action_map={"post":"republish"})),
    path("schedule-releases/<int:pk>/options/", ReleaseOptions.as_view(action_map={"get":"republish"})),
]
