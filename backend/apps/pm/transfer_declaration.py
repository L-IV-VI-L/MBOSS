"""转部门动作挂在项目档案下，办理、读取目标部门与复核字段均可单独授权。"""

from dataclasses import replace
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec

COMMANDS = {
    "propose_transfer": (
        ("expected_revision_no", "target_department_id", "transfer_effective_on", "transfer_reason"),
        (),
    ),
    "approve_transfer": (("transfer_id",), ()),
    "reject_transfer": (("transfer_id", "transfer_review_note"), ()),
}
LABELS = {
    "transfer_id": "转部门提报编号",
    "target_department_id": "转入部门编号",
    "transfer_from": "转出部门",
    "transfer_to": "转入部门",
    "transfer_effective_on": "指定生效日",
    "transfer_reason": "转部门原因",
    "transfer_status": "办理状态",
    "transfer_review_note": "复核说明",
    "transfer_reviewed_at": "复核时间",
    "transfer_applied_at": "实际办理生效时间",
    "transfer_submitted_at": "提报时间",
}


def with_transfer_actions(resource):
    if resource.key != "project":
        return resource
    writes = {field for required, _ in COMMANDS.values() for field in required}
    fields = tuple(
        FieldSpec(key, label, FieldClass.CONTROLLED, writable=key in writes) for key, label in LABELS.items()
    )
    names = {
        "propose_transfer": "提报转部门",
        "approve_transfer": "通过转部门",
        "reject_transfer": "驳回转部门",
    }
    actions = tuple(
        ActionSpec(
            key, label, allows_write=True, state_rule="当前项目部门经理提报，另一名有权管理两个部门的人员复核。"
        )
        for key, label in names.items()
    )
    return replace(resource, fields=resource.fields + fields, actions=resource.actions + actions)
