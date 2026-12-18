"""按计划全时段解析项目直播间中的可见排班成员。"""
from collections import Counter, defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.rbac.api.business import projected_list
from apps.hr.models import Assignment
from apps.hr.workbench_actions import roster_rows
from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.models import GrantField
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .declaration import SHIFT_REQUIRED
from .models import ConfirmationStatus, Project, ProjectMember, ShiftParticipant
from .services.operations import _decimal, _locked_room, record_project_member
from .services.schedule_staffing import StaffingScope, check_staffing, load_staffing_sources, lock_schedule_employees
from .services.scheduling import ShiftConflictError, _period, overlapping_shifts, validate_new_shift_period
from .workbench_params import day, instant, room_link


PERSON_FIELDS = {"host_id": "HOST", "second_host_id": "HOST", "control_id": "CONTROL"}


class OptionsPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_room_id", "business_date",
                            "planned_start_at", "planned_end_at", "field", "for_binding")


class ShiftConflictResponse:
    """保留统一拒绝审计，只用状态码提示班次冲突，不回传其他项目、人员或时间。"""

    def handle_exception(self, exc):
        response = super().handle_exception(exc)
        if isinstance(exc, ShiftConflictError):
            response.status_code = 409
        return response


def require_staff_fields(policy):
    """选人、提交及回读使用同一组授权的来源字段。"""
    policy.require_query_fields("pm.member", "view", ("project_room_id", "role_code", "employee_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project", "view", ("starts_on", "ends_on"))
    policy.require_query_fields("hr.employee", "view", ("employee_id", "hired_on", "left_on"))


def covered_assignments(policy, room, start, end, *, role, employee_id=None):
    """返回覆盖全时段的可读任职。跨午夜调岗须对涉及的每段任职都有员工编号读取权。"""
    ids = None if employee_id is None else [employee_id]
    return covered_periods(policy, room, [(start, end)], role=role, employee_ids=ids)[0]


def covered_periods(policy, room, periods, *, role, employee_ids):
    """人员和任职资料按范围读一次，再逐班核对有效期。跨日资格不能只看首日。"""
    windows = [StaffingScope(room.pk, start, end, []) for start, end in periods]
    if not windows:
        return []
    bounds = [window.days() for window in windows]
    assignments = policy.scope("hr.employee", "view").filter(Assignment.objects.select_related("employment__employee"))
    members = ProjectMember.objects.filter(
        project=room.project, project_room=room, role_code=role, status_code=ConfirmationStatus.CONFIRMED,
        valid_from__lte=max(first for first, _ in bounds),
        employee_id__in=assignments.order_by().values("employment__employee_id"),
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=min(last for _, last in bounds)))
    if employee_ids is not None:
        members = members.filter(employee_id__in=employee_ids)
    visible = policy.scope("pm.member", "view").filter(members)
    rows = list(visible.order_by("employee_id", "pk").values_list("employee_id", "pk", "valid_from", "valid_to"))
    for window, (first, last) in zip(windows, bounds):
        links = [(pk, link) for pk, link, since, until in rows if since <= first and (until is None or until > last)]
        counts = Counter(person for person, _ in links)
        # 创建服务按员工及岗位匹配唯一关系，有歧义的记录先在人员档案中更正。
        window.rows.extend({"employee_id": person, "member_id": link_id, "role_code": role}
                           for person, link_id in links if counts[person] == 1)
    return _visible_assignments(policy, windows, assignments)


def _visible_assignments(policy, windows, assignments, *, require_visible=False):
    """查询时筛除越权人员，单人关联提交时越权与业务时段不符分开处理。"""
    if not any(window.rows for window in windows):
        return [{} for _ in windows]
    sources = load_staffing_sources(windows)
    # check_staffing 对有完整覆盖的任用返回来源，对缺日或重叠者返回 issues。
    groups = [check_staffing(window, None, set(), sources)["participants"] for window in windows]
    source_ids = {slot["assignment_id"] for group in groups for person in group for slot in person.get("assignments", [person])}
    allowed = {row.pk: row for row in assignments.filter(pk__in=source_ids)
               if policy.read_fields("hr.employee", "view", row).get("employee_id") == GrantField.ReadState.PLAIN}
    if require_visible and source_ids - allowed.keys():
        raise PolicyDenied()
    result = []
    for group in groups:
        visible = {}
        for person in group:
            segments = person.get("assignments", [person])
            if all(slot["assignment_id"] in allowed for slot in segments):
                visible[person["employee_id"]] = [allowed[slot["assignment_id"]] for slot in segments]
        result.append(visible)
    return result


def _binding_assignments(policy, room, start, end, role, employee_id):
    """待关联人须当日在职，并在班次涉及的每一段任职中可见。"""
    window = StaffingScope(room.pk, start, end, [])
    first, _ = window.days()
    existing = ProjectMember.objects.filter(
        project_room=room, role_code=role, status_code=ConfirmationStatus.CONFIRMED,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=first))
    if room.valid_to:
        existing = existing.filter(valid_from__lt=room.valid_to)
    scope = policy.scope("hr.employee", "view")
    current = scope.filter(roster_rows("current")).exclude(employment__employee_id__in=existing.values("employee_id"))
    if employee_id is not None:
        current = current.filter(employment__employee_id=employee_id)
    # require_staff_fields 已确认员工编号在整个可见范围均为明文。
    ids = current.order_by("employment__employee_id").values_list("employment__employee_id", flat=True).distinct()
    window.rows.extend({"employee_id": pk, "member_id": None, "role_code": role} for pk in ids)
    assignments = scope.filter(Assignment.objects.select_related("employment__employee"))
    return _visible_assignments(policy, [window], assignments, require_visible=employee_id is not None)[0]


def available_assignments(policy, room, start, end, *, role, for_binding=False, employee_id=None, exclude_shift_id=None):
    """只在选择候选时筛掉占用者。班次详情、已选原班人员和幂等重放不做此过滤。"""
    if for_binding:
        jobs = _binding_assignments(policy, room, start, end, role, employee_id)
    else:
        jobs = covered_assignments(policy, room, start, end, role=role, employee_id=employee_id)
    occupied = overlapping_shifts(start, end, exclude_shift_id=exclude_shift_id).filter(
        participants__employee_id__in=jobs.keys(),
    ).values_list("participants__employee_id", flat=True)
    for pk in occupied:
        jobs.pop(pk, None)
    return jobs


def covered_staff(policy, room, start, end, *, role, employee_id=None):
    """选人等既有调用以覆盖时段的首段任职标识这名员工。"""
    jobs = covered_assignments(policy, room, start, end, role=role, employee_id=employee_id)
    return [segments[0] for segments in jobs.values()]


def planned_people(policy, room, start, end, data):
    """把表单中的人员和百分数交给排班服务，实际业绩仍由实播归因登记。"""
    require_staff_fields(policy)
    people = []
    if "second_host_share_percent" in data and "second_host_id" not in data:
        raise ValidationError("请先选择第二名主播。")
    if "second_host_id" in data and not {"host_share_percent", "second_host_share_percent"} <= data.keys():
        raise ValidationError("双主播均须填写计划份额。")
    shares = {"host_id": "host_share_percent", "second_host_id": "second_host_share_percent"}
    for field, role in PERSON_FIELDS.items():
        if field not in data:
            continue
        employee_id = positive_id(data[field])
        if not covered_staff(policy, room, start, end, role=role, employee_id=employee_id):
            raise PolicyDenied()
        person = {"employee_id": employee_id, "role_code": role, "display_order": len(people)}
        share_key = shares.get(field)
        if share_key and share_key in data:
            percent = _decimal(data[share_key], share_key, 9, 6)
            if percent is None or not 10 <= percent <= 100:
                raise ValidationError("主播计划份额须在 10% 至 100% 之间。")
            person["performance_share"] = percent / 100
        people.append(person)
    return people


def crew_name(policy, segments, name):
    """跨部门班次只展示每段任职都允许识别的员工；姓名采用各段中最受限的显示方式。"""
    states = []
    for job in segments:
        fields = policy.read_fields("hr.employee", "view", job)
        if fields["employee_id"] != "PLAIN":
            return None
        states.append((job, fields["full_name"]))
    if not states:
        return None
    if any(state == "HIDDEN" for _, state in states):
        return {}
    target = next((job for job, state in states if state == "MASKED"), segments[0])
    return policy.project("hr.employee", "view", target, {"full_name":name}) if name else {}


def project_crew(policy, shift, rows, name_for):
    """当前计划和发布快照共用岗位顺序及份额字段；先定第一、第二主播，再裁剪各人。"""
    states = policy.read_fields("pm.shift", "view", shift)
    output = []
    host_number = 0
    for person in rows:
        if person["role_code"] not in ("HOST", "CONTROL"):
            continue
        field, share_field = "control_id", None
        if person["role_code"] == "HOST":
            host_number += 1
            field, share_field = (("host_id", "host_share_percent") if host_number == 1
                                  else ("second_host_id", "second_host_share_percent"))
        if states.get(field) != GrantField.ReadState.PLAIN:
            continue
        name = name_for(person)
        if name is None:
            continue
        values = {field: person["employee_id"]}
        if share_field and person.get("performance_share") is not None:
            values[share_field] = format((Decimal(person["performance_share"]) * 100).normalize(), "f")
        output.append({**policy.project("pm.shift", "view", shift, values), **name})
    return output


def staff_window_key(shift, role):
    """同房间、角色和自然日区间才共享任职结果，恰好零点结束不多占一天。"""
    scope = StaffingScope(shift.project_room_id, shift.planned_start_at, shift.planned_end_at, [])
    return shift.project_room_id, scope.days(), role


def staff_windows(policy, room, role, selected):
    """批量核对一个房间一种角色，只在当前请求的当前批次内复用可见任职。"""
    periods = {}
    employees = set()
    for shift, employee_id in selected:
        key = staff_window_key(shift, role)
        periods.setdefault(key, (shift.planned_start_at, shift.planned_end_at))
        employees.add(employee_id)
    if not periods:
        return {}
    groups = covered_periods(policy, room, list(periods.values()), role=role, employee_ids=employees)
    return dict(zip(periods, groups, strict=True))


def page_shift_crews(policy, shifts):
    """已按班次权限过滤的单页，先核对项目、房间和字段，再分组读取参与人和任职。"""
    permitted = {}
    try:
        require_staff_fields(policy)
    except PolicyDenied:
        return {}
    allowed_rooms = {}
    for shift in shifts:
        room = shift.project_room
        if room.pk not in allowed_rooms:
            try:
                policy.require_object("pm.project_room", "view", room)
                policy.require_object("pm.project", "view", room.project)
            except PolicyDenied:
                allowed_rooms[room.pk] = False
            else:
                allowed_rooms[room.pk] = True
        if allowed_rooms[room.pk]:
            permitted[shift.pk] = shift
    people = defaultdict(list)
    groups = defaultdict(list)
    rows = ShiftParticipant.objects.filter(shift_id__in=permitted.keys()).order_by(
        "shift_id", "display_order", "employee_id", "role_code",
    ).values("shift_id", "employee_id", "role_code", "performance_share")
    for person in rows:
        shift = permitted[person["shift_id"]]
        people[shift.pk].append(person)
        if person["role_code"] in ("HOST", "CONTROL"):
            groups[shift.project_room_id, person["role_code"]].append((shift, person["employee_id"]))
    cache = {}
    for (_, role), selected in groups.items():
        try:
            cache.update(staff_windows(policy, selected[0][0].project_room, role, selected))
        except PolicyDenied:
            # 合并范围不可读时，沿用原来的逐班次检查。
            return {s.pk: shift_crew_detail(policy, s, rows=people[s.pk]) for s in permitted.values()}

    # 仅在本次快照内复用相同员工及完全相同的任职段，敏感字段必须保留逐次读取审计。
    names = {}
    cache_names = any(field.key == "full_name" and not field.is_sensitive
                      for field in policy.catalog.resources["hr.employee"].fields)

    def readable_name(shift, person):
        role = person["role_code"]
        key = staff_window_key(shift, role)
        employee_id = person["employee_id"]
        jobs = cache.get(key, {}).get(employee_id)
        if not jobs:
            return None
        identity = (shift.project_room_id, role, employee_id, tuple(job.pk for job in jobs))
        if cache_names and identity in names:
            return names[identity]
        visible = crew_name(policy, jobs, jobs[0].employment.employee.full_name)
        if cache_names:
            names[identity] = visible
        return visible

    result = {}
    for shift in permitted.values():
        try:
            result[shift.pk] = project_crew(
                policy, shift, people[shift.pk], lambda person, row=shift: readable_name(row, person),
            )
        except PolicyDenied:
            result[shift.pk] = []
    return result


def shift_crew_detail(policy, shift, *, rows=None, staff_cache=None):
    """同一页内复用相同房间及自然日的任职核对结果。人员来自各班当前版本。"""
    cache = {} if staff_cache is None else staff_cache
    room, start, end = shift.project_room, shift.planned_start_at, shift.planned_end_at
    days = StaffingScope(room.pk, start, end, []).days()

    def name_for(person):
        key = (room.pk, days, person["role_code"])
        if key not in cache:
            cache[key] = covered_assignments(policy, room, start, end, role=person["role_code"])
        jobs = cache[key].get(person["employee_id"])
        return crew_name(policy, jobs, jobs[0].employment.employee.full_name) if jobs else None

    try:
        policy.require_object("pm.project_room", "view", room)
        policy.require_object("pm.project", "view", room.project)
        require_staff_fields(policy)
        if rows is None:
            rows = shift.participants.order_by("display_order", "employee_id", "role_code").values(
                "employee_id", "role_code", "performance_share")
        return project_crew(policy, shift, rows, name_for)
    except PolicyDenied:
        return []


def published_crew(policy, owner, snapshot):
    """按快照的项目与任职部门读当时的人员；缺少任职归属的旧版只允许全范围读取。"""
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


def employee_option(policy, jobs):
    """姓名和工号均须遵循跨日任职中最严格的读取权限。"""
    person = jobs[0].employment
    name = crew_name(policy, jobs, person.employee.full_name)
    if name is None:
        raise PolicyDenied("field")
    option = {"employee_id": person.employee_id, **name}
    if all(policy.read_fields("hr.employee", "view", job).get("employee_no") == GrantField.ReadState.PLAIN
           for job in jobs):
        option["employee_no"] = person.employee_no
    return option


def _require_binding(policy, room):
    if room.project.status_code != Project.Status.ONGOING:
        raise PolicyDenied()
    fields = dict.fromkeys(("project_room_id", "employee_id", "role_code", "valid_from"))
    if room.valid_to:
        fields["valid_to"] = room.valid_to
    owner = room.project.department_id
    policy.require_object("pm.member", "view", Ownership(department_id=owner))
    check_target(policy, "pm.member", owner, fields)


def _selection(policy, room, data, *, binding):
    field = data.get("field", "host_id")
    if not isinstance(field, str) or field not in PERSON_FIELDS or (binding and field == "second_host_id"):
        raise ValidationError("请选择排班人员类型。")
    # 与项目及房间选项保持一致，不能绕过任一排班必填项的写权限。
    check_target(policy, "pm.shift", room.project.department_id, dict.fromkeys((*SHIFT_REQUIRED, field)))
    require_staff_fields(policy)
    start, end = instant(data.get("planned_start_at")), instant(data.get("planned_end_at"))
    business_date = day(data.get("business_date"))
    if binding:
        _require_binding(policy, room)
        validate_new_shift_period(room, business_date, start, end)
    else:
        _period(room, business_date, start, end)
    return PERSON_FIELDS[field], business_date, start, end


class ShiftMemberBinding(ShiftConflictResponse, BusinessListView):
    """在成员写事务中锁定房间和员工，按排班全时段复核后才创建关联。"""
    resource_code = "pm.member"
    action_map = {"post": "create"}
    http_method_names = ["post"]
    writable_fields = required_fields = ("project_room_id", "field", "employee_id", "business_date",
                                         "planned_start_at", "planned_end_at")

    def create(self, context, data):
        room = room_link(context, data["project_room_id"])
        _locked_room(room.pk)
        # 项目锁可能应用已到期的转部门，须重新检查归属。
        room = room_link(context, room.pk)
        role, first, start, end = _selection(context, room, data, binding=True)
        pk = positive_id(data["employee_id"])
        related(context, "hr.employee", roster_rows("current"), employment__employee_id=pk)
        lock_schedule_employees([pk])
        if not available_assignments(context, room, start, end, role=role, for_binding=True, employee_id=pk):
            raise ShiftConflictError("该员工无法在所选时段关联，请刷新候选人员。")
        return record_project_member(project_id=room.project_id, project_room_id=room.pk, employee_id=pk,
                                     role_code=role, valid_from=first, valid_to=room.valid_to,
                                     actor_id=context.current_user().pk)


class ShiftHostOptions(ResourceAPIView):
    """只向本房间可创建班次的经办人分页返回匹配的主播或场控，提交时重新核实。"""
    resource_code = "pm.shift"
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        params = request.query_params
        validate_query(request, OptionsPage.allowed_query_params)
        raw = params.get("project_room_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请选择项目直播间。")
        room = room_link(self.policy, int(raw))
        if params.get("for_binding", "0") not in ("0", "1"):
            raise ValidationError("关联选项无效。")
        binding = params.get("for_binding") == "1"
        role, _, start, end = _selection(self.policy, room, params, binding=binding)
        rows = available_assignments(self.policy, room, start, end, role=role, for_binding=binding)
        pagination = OptionsPage()
        page = pagination.paginate_queryset(sorted(rows), request)
        items = [employee_option(self.policy, rows[pk]) for pk in page]
        response = pagination.get_paginated_response(items)
        if not binding and params.get("field") != "second_host_id":
            try:
                _require_binding(self.policy, room)
                response.data["can_bind"] = True
                response.data["bind_until"] = room.valid_to
            except PolicyDenied:
                pass
        return response
