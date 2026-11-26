"""班次违规事实的工作台字段，沿实播确认时的项目部门和来源排班限定查看范围。"""

from apps.rbac.services.business_resources import form_resource
from .historical_ownership import with_frozen_department
from .operating_scope import scheduled_view
from .violations_models import Violation

FIELDS = {
    "id": "编号",
    "project_id": "项目",
    "session_id": "实播场次",
    "planned_shift_id": "来源排班",
    "shift_code": "班次",
    "business_date": "业务日",
    "occurred_at": "发生时间",
    "occurrence_count": "本次违规次数",
    "level_code": "违规等级",
    "assessment_point": "考核点",
    "description": "事实说明",
    "action_code": "实际处理",
    "stop_duration_minutes": "停播分钟数",
    "restriction_ends_at": "限制截止时间",
    "treatment_note": "处理说明",
    "correction_reason": "更正原因",
    "source_reference": "原始依据",
    "revision_no": "版本",
    "status_code": "状态",
}
VIOLATION = scheduled_view(
    with_frozen_department(
        form_resource(
            "violation",
            "班次违规",
            Violation,
            "/pm/violations",
            FIELDS,
            department_path="project.department_id",
        ),
        "session.project_version.department_id",
    ),
    "session__planned_shift_id",
    ("CONTROL",),
)
