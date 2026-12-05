"""班次违规事实的工作台字段，沿实播确认时的项目部门和来源排班限定查看范围。"""

from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .historical_ownership import with_frozen_department
from .operating_scope import scheduled_view
from .violations_models import Violation, ViolationRule

RESOURCE = "pm.violation"
ENTRY_RESOURCE = "pm.violation_entry"
RULE_RESOURCE = "pm.violation_rule"
ENTRY = ("participant_id", "occurred_at", "occurrence_count", "assessment_point", "description",
         "action_code", "stop_duration_minutes", "source_reference")
RULE_FIELDS = {"window_days": "累计自然日数", "repeat_count": "重复违规起算次数",
               "major_stop_minutes": "五级停播起点（分钟）", "long_stop_days": "长期停播分界（天）",
               "boundary_level": "恰好达到分界时的等级", "change_reason": "规则变更说明"}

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
    "participant_id": "责任人实播参与段",
    "cumulative_count": "同人同考核点累计次数",
    "registered_count": "登记时累计次数",
    "rule_basis": "采用的分级规则",
    "review_note": "复核意见",
    "supersedes_id": "上一版违规原单",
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

# 既有查看字段和只读排班范围继续沿用。经办及复核独立授予，原有授权无需升级。
WRITE_FIELDS = (*ENTRY, "correction_reason", "review_note")
VIOLATION_ENTRY = replace(with_frozen_department(form_resource(
    "violation_entry", "班次违规办理", Violation, "/pm/violations", {"id":"编号", **{key:FIELDS[key] for key in WRITE_FIELDS}},
    department_path="project.department_id", writable=WRITE_FIELDS, extra_actions=(
        ActionSpec("revise", "更正班次违规", allows_write=True, state_rule="基于当前事实版本和同场次实际参与段更正"),
        ActionSpec("review", "独立复核班次违规", allows_write=True, state_rule="由另一人核对当前待复核原单及累计"),
    ),
), "session.project_version.department_id"), menus=())

# 规则全公司共用。项目范围内的登记权不能顺带修改其他项目此后采用的规则。
VIOLATION_RULE = replace(form_resource(
    "violation_rule", "班次违规分级规则", ViolationRule, "/pm/violations",
    {"id": "编号", "revision_no": "规则版本", **RULE_FIELDS}, writable=RULE_FIELDS,
), menus=())
