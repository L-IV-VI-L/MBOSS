"""审核窗口只读取这份待审申请冻结的原计划及拟改计划。"""
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import ProjectVersion
from .shift_candidates import PERSON_FIELDS, published_crew


PLAN_FIELDS = ("planned_start_at", "planned_end_at", "status_code")


def review_preview(policy, shift, change, *, include_crew=True):
    """两个方案分别按所用项目版本授权，再与当前班次的可见字段取交集。"""
    before, after = change.before_snapshot, change.after_snapshot
    versions = ProjectVersion.objects.filter(
        project_id=shift.project_room.project_id,
        pk__in={before.get("project_version_id"), after.get("project_version_id")} - {None},
    )
    departments = dict(versions.values_list("pk", "department_id"))
    states = policy.read_fields("pm.shift", "view", shift)

    def plan(snapshot):
        version = snapshot.get("project_version_id")
        owner = Ownership(department_id=departments.get(version))
        try:
            frozen = states
            if version not in departments or version != shift.project_version_id:
                frozen = policy.read_fields("pm.shift", "view", owner)
        except PolicyDenied:
            return {}
        visible = {field for field, state in states.items() if state == "PLAIN" and frozen[field] == "PLAIN"}
        result = {key: snapshot[key] for key in PLAN_FIELDS if key in visible and key in snapshot}
        if not include_crew or not {"project_room_id", "planned_start_at", "planned_end_at"} <= visible:
            return result
        try:
            policy.require_object("pm.project", "view", owner)
            rooms = policy.read_fields("pm.project_room", "view", owner)
            if rooms["id"] == rooms["project_id"] == "PLAIN" and snapshot.get("project_room_id") == shift.project_room_id:
                crew = published_crew(policy, owner, snapshot)
                # 项目转部门后，原版可见的人员编号或份额在当前班次也须可读。
                visible_slots = visible.intersection(PERSON_FIELDS)
                people = [
                    {key: value for key, value in person.items() if key == "full_name" or key in visible}
                    for person in crew if visible_slots.intersection(person)
                ]
                if people:
                    result["crew"] = people
        except PolicyDenied:
            pass
        return result

    details = policy.project("pm.shift", "view", shift, {
        "pending_change_id": change.pk,
        "base_revision_no": change.base_revision_no,
        "change_reason": change.reason,
        "shift_code": shift.shift_code,
        "business_date": shift.business_date,
    })
    return {**details, "before": plan(before), "after": plan(after)}
