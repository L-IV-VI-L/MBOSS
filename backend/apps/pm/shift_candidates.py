"""按计划全时段解析项目直播间中的可见排班成员。"""
from collections import Counter
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.hr.models import Assignment
from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id
from apps.rbac.models import GrantField
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import ConfirmationStatus, Project, ProjectMember
from .services.operations import _decimal
from .services.schedule_staffing import StaffingScope, check_staffing, load_staffing_sources
from .services.scheduling import _period
from .workbench_params import day, instant, room_link


PERSON_FIELDS = {"host_id": "HOST", "second_host_id": "HOST", "control_id": "CONTROL"}


class OptionsPage(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_room_id", "business_date",
                            "planned_start_at", "planned_end_at", "field")


def require_staff_fields(policy):
    """选人、提交及回读使用同一组授权的来源字段。"""
    policy.require_query_fields("pm.member", "view", ("project_room_id", "role_code", "employee_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project_room", "view", ("id", "project_id", "valid_from", "valid_to"))
    policy.require_query_fields("pm.project", "view", ("starts_on", "ends_on"))
    policy.require_query_fields("hr.employee", "view", ("employee_id", "hired_on", "left_on"))


def covered_assignments(policy, room, start, end, *, role, employee_id=None):
    """返回覆盖全时段的可读任职。跨午夜调岗须对涉及的每段任职都有员工编号读取权。"""
    window = StaffingScope(room.pk, start, end, [])
    first, last = window.days()
    assignments = policy.scope("hr.employee", "view").filter(Assignment.objects.select_related("employment__employee"))
    members = ProjectMember.objects.filter(
        project=room.project, project_room=room, role_code=role, status_code=ConfirmationStatus.CONFIRMED,
        valid_from__lte=first, employee_id__in=assignments.order_by().values("employment__employee_id"),
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=last))
    if employee_id is not None:
        members = members.filter(employee_id=employee_id)
    visible = policy.scope("pm.member", "view").filter(members)
    links = list(visible.order_by("employee_id", "pk").values_list("employee_id", "pk"))
    counts = Counter(person for person, _ in links)
    # 创建服务按员工及岗位匹配唯一关系，有歧义的记录先在人员档案中更正。
    window.rows.extend({"employee_id": person, "member_id": link_id, "role_code": role}
                       for person, link_id in links if counts[person] == 1)
    if not window.rows:
        return {}
    review = check_staffing(window, None, set(), load_staffing_sources([window]))
    # check_staffing 对有完整覆盖的任用返回来源，对缺日或重叠者返回 issues。
    participants = review["participants"]
    source_ids = {slot["assignment_id"] for person in participants for slot in person.get("assignments", [person])}
    allowed = {row.pk: row for row in assignments.filter(pk__in=source_ids)
               if policy.read_fields("hr.employee", "view", row).get("employee_id") == GrantField.ReadState.PLAIN}
    result = {}
    for person in participants:
        segments = person.get("assignments", [person])
        if all(slot["assignment_id"] in allowed for slot in segments):
            result[person["employee_id"]] = [allowed[slot["assignment_id"]] for slot in segments]
    return result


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


class ShiftHostOptions(ResourceAPIView):
    """只向本房间可创建班次的经办人分页返回匹配主播；提交时重新核实。"""
    resource_code = "pm.shift"
    action_map = {"get": "create"}

    def get(self, request):
        params = request.query_params
        validate_query(request, OptionsPage.allowed_query_params)
        raw = params.get("project_room_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise ValidationError("请选择项目直播间。")
        room = room_link(self.policy, int(raw))
        field = params.get("field", "host_id")
        if field not in PERSON_FIELDS:
            raise ValidationError("请选择排班人员类型。")
        check_target(self.policy, self.resource_code, room.project.department_id, {field: None, "project_room_id": None})
        require_staff_fields(self.policy)
        start, end = instant(params.get("planned_start_at")), instant(params.get("planned_end_at"))
        _period(room, day(params.get("business_date")), start, end)
        rows = covered_staff(self.policy, room, start, end, role=PERSON_FIELDS[field])
        pagination = OptionsPage()
        page = pagination.paginate_queryset(rows, request)
        items = [self.policy.project("hr.employee", "view", row, {"employee_id": row.employment.employee_id,
            "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no}) for row in page]
        response = pagination.get_paginated_response(items)
        # 只在可写该房间成员的范围内提供快捷关联。真正提交仍走成员接口、复核并审计。
        if room.project.status_code == Project.Status.ONGOING:
            fields = dict.fromkeys(("project_room_id", "employee_id", "role_code", "valid_from"))
            if room.valid_to:
                fields["valid_to"] = room.valid_to
            try:
                check_target(self.policy, "pm.member", room.project.department_id, fields)
                response.data["can_bind"] = True
                response.data["bind_until"] = room.valid_to
            except PolicyDenied:
                pass
        return response
