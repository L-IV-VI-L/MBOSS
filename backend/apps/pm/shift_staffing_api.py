"""正式排班的任职复核。对完整班次授权，避免复核人对不可见的员工或任职段代签。"""
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.api.protocol import error_payload
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import Shift, ShiftChange
from .services.operations import _required_text
from .services.schedule_staffing import lock_schedule_employees
from .services.scheduling import _lock_shift, get_shift_staffing_reviews, review_shift_staffing
from .shift_candidates import require_staff_fields
from .workbench_specs import specs


RESOURCE = "pm.shift"
EDIT_FIELDS = specs("shift")["edit"][0]
PLAN_FIELDS = ("id", "status_code", "pending_change_id", "base_revision_no", "project_room_id",
               "business_date", "planned_start_at", "planned_end_at")
STAFF_FIELDS = ("employee_id", "full_name", "department_id", "position_id", "position_name", "hired_on", "left_on")
PRIVATE = {"Cache-Control": "private, no-store"}


def _plain(policy, resource, source, keys):
    states = policy.read_fields(resource, "view", source)
    if any(states.get(key) != "PLAIN" for key in keys):
        raise PolicyDenied("field")
    return states


def _segments(policy, person, departments):
    """两版来源独立核验各段归属；按冻结的部门名称和岗位名展示，不借当前部门读原部门。"""
    if not person:
        return []
    segments = []
    for slot in person.get("assignments", [person]):
        owner = Ownership(department_id=slot.get("department_id"))
        # 仅在本次读取内复用同一归属的字段检查。提交时在锁内从空表重新验证。
        if owner not in departments:
            states = _plain(policy, "hr.employee", owner, STAFF_FIELDS)
            _plain(policy, "hr.department", owner, ("name",))
            departments[owner] = states
        states = departments[owner]
        info = {"department_name": slot.get("department_name"), "position_name": slot.get("position_name"),
                "hired_on": person.get("employment_hired_on")}
        if states.get("effective_on") == "PLAIN":
            info["effective_on"] = slot.get("assignment_valid_from")
        if states.get("employment_type_code") == "PLAIN":
            info["employment_type_code"] = slot.get("employment_type_code")
        segments.append(info)
    return segments


def _plan_fields(policy, shift):
    """先检查调整权和计划可见性，再判定班次取消或待审状态。"""
    policy.require_write_fields(RESOURCE, "edit", shift, EDIT_FIELDS)
    return _plain(policy, RESOURCE, shift, PLAN_FIELDS)


def _participants(policy, shift, review, fields, departments):
    """只展示核对所需的两份任职信息；任一栏位无权则不开放整班确认。"""
    room = shift.project_room
    policy.require_object("pm.project", "view", room.project)
    policy.require_object("pm.project_room", "view", room)
    policy.require_object("pm.member", "view", Ownership(department_id=room.project.department_id))
    historical = getattr(shift.project_version, "department_id", None)
    if historical != room.project.department_id:
        # 转部门前的成员关系还要核对当时的项目归属。无历史归属时只允许全范围。
        owner = Ownership(department_id=historical)
        for resource in ("pm.project", "pm.project_room", "pm.member"):
            policy.require_object(resource, "view", owner)

    def key(row):
        return row["employee_id"], row["role_code"]

    prior = {key(row): row for row in review["baseline_participants"]}
    current = {key(row): row for row in review["participants"]}
    issues = {key(row): row for row in review["issues"]}
    output = []
    hosts = 0
    for person in [*current, *(k for k in issues if k not in current)]:
        employee_id, role = person
        field = "control_id"
        if role == "HOST":
            hosts += 1
            field = "host_id" if hosts == 1 else "second_host_id"
        if role not in ("HOST", "CONTROL") or fields.get(field) != "PLAIN":
            raise PolicyDenied("field")
        # 任职缺口没有可验证的当前部门，只有公司范围人事读权能核对该人的阻断信息。
        if person not in current:
            _plain(policy, "hr.employee", Ownership(), STAFF_FIELDS)
        issue = issues.get(person, {})
        output.append({"employee_id": employee_id, "full_name": current.get(person, issue)["employee_name"],
                       "role_code": role, "issue_code": issue.get("code"),
                       "before": _segments(policy, prior.get(person), departments),
                       "after": _segments(policy, current.get(person), departments)})
    return output


def staffing_statuses(policy, rows, *, publishing=False):
    """按页共用服务层的任职检查。发布人只能知道受限班次不可选，不能反查变动类型。"""
    active = [row for row in rows if row.status_code != Shift.Status.CANCELLED
              and not getattr(row, "pending_change_id", None)]
    if not active:
        return {}
    can_review = True
    try:
        policy.require_action(RESOURCE, "edit")
        require_staff_fields(policy)
    except PolicyDenied:
        if not publishing:
            return {}
        can_review = False
    reviews = get_shift_staffing_reviews(active, include_baseline=can_review)
    states, departments = {}, {}
    for shift in active:
        review = reviews[shift.pk]
        if review["status_code"] == "CLEAR":
            continue
        if publishing:
            states[shift.pk] = "UNAVAILABLE"
        if can_review:
            try:
                _participants(policy, shift, review, _plan_fields(policy, shift), departments)
            except PolicyDenied:
                continue
            states[shift.pk] = review["status_code"]
    return states


def _preview(policy, shift):
    fields = _plan_fields(policy, shift)
    require_staff_fields(policy)
    if shift.status_code == Shift.Status.CANCELLED or shift.changes.filter(review_status_code=ShiftChange.Review.PENDING).exists():
        raise ValidationError("请先核对当前班次状态。")
    review = get_shift_staffing_reviews([shift], include_baseline=True)[shift.pk]
    result = {"base_revision_no": shift.current_revision_no, "status_code": review["status_code"],
              "participants": _participants(policy, shift, review, fields, {}), "fingerprint": None}
    if review["status_code"] == "REVIEW_REQUIRED":
        # 将所见摘要、原始来源和经办人签在一起。客户端不能直接提供服务层指纹。
        content = json.dumps([policy.current_user().pk, shift.pk, review["fingerprint"], result], sort_keys=True)
        result["fingerprint"] = salted_hmac("pm.shift.staffing-review", content, algorithm="sha256").hexdigest()
    return result, review["fingerprint"]


class ShiftStaffingReview(ResourceAPIView):
    """预览和提交共用同一授权声明，申请只接受基线、摘要校验值及复核说明。"""

    resource_code = RESOURCE
    action_map = {"get": "edit", "post": "edit"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request)
        shift = related(self.policy, RESOURCE, Shift.objects.select_related("project_room__project", "project_version"), pk=pk)
        result, _ = _preview(self.policy, shift)
        record_read(actor=self.policy.current_user(), resource=RESOURCE, action="staffing_review", target=pk)
        return Response(result, headers=PRIVATE)

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) != {"base_revision_no", "fingerprint", "change_reason"}:
            raise ValidationError("请核对任职复核字段。")
        base = positive_id(data["base_revision_no"])
        token = _required_text(data["fingerprint"], "fingerprint", 64)
        reason = _required_text(data["change_reason"], "change_reason", 4000)
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            original = related(policy, RESOURCE, Shift.objects.all(), pk=pk)
            policy.require_write_fields(RESOURCE, "edit", original, EDIT_FIELDS)
            # 沿用排班服务的项目、班次、员工锁顺序。锁内重读确认前所见资料。
            shift = _lock_shift(original.pk)
            lock_schedule_employees(shift.participants.values_list("employee_id", flat=True))
            result, source = _preview(policy, shift)
            if (result["base_revision_no"] != base or not result["fingerprint"]
                    or not constant_time_compare(result["fingerprint"], token)):
                return Response(error_payload(409), status=409, headers=PRIVATE)
            actor = policy.current_user()
            review_shift_staffing(shift_id=shift.pk, base_revision_no=base, fingerprint=source, reason=reason, actor_id=actor.pk)
            record_change(actor=actor, resource="pm.shift.action.edit", action="policy.write", target=shift)
        return Response(status=204, headers=PRIVATE)
