"""经营异常单按来源部门授权，负责人、执行人、部门经理分别办理自己的环节。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .exception_models import ProjectException

RESOURCE = "pm.project_exception"
CREATE_FIELDS = ("project_id", "month", "source_type", "source_id", "title", "description")
COMMAND_FIELDS = {
    "assign": ("revision", "assignee_id", "due_on", "note"),
    "feedback": ("revision", "note", "evidence"),
    "review": ("revision", "decision", "note", "evidence"),
}
FIELDS = {
    "id": "异常单号", "project_id": "品牌项目编号", "project_name": "项目名称", "month": "归属月",
    "source_type": "来源类型", "source_id": "来源单号", "source_label": "来源说明", "title": "异常标题",
    "description": "发现说明", "status": "办理状态", "revision": "办理版本", "assignee_id": "执行成员编号",
    "assignee_label": "执行成员", "due_on": "执行期限", "note": "办理说明", "evidence": "验证依据",
    "decision": "复盘决定", "actor": "经办账号", "created_at": "办理时间", "action": "办理步骤",
    "verification_shift_id": "验证班次编号", "verification_shift_label": "验证班次",
}
EXCEPTION = form_resource("project_exception", "项目异常", ProjectException, "/pm/project-exceptions", FIELDS,
    department_path="department_id", writable=(*CREATE_FIELDS, "revision", "assignee_id", "due_on", "note",
    "evidence", "decision", "verification_shift_id"), extra_actions=tuple(ActionSpec(key, label, allows_write=True, state_rule=rule)
        for key, label, rule in (
            ("assign", "分派异常", "项目负责人或部门经理分派待分派或执行中的异常"),
            ("feedback", "反馈执行结果", "本人已受派并仍是项目成员"),
            ("review", "复盘项目异常", "本项目另一位部门经理复盘已反馈的异常"),
        )))
