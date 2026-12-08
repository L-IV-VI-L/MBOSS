"""工作台实播及个人业绩来源。四类记录均沿实际直播间的项目部门授权。"""

from dataclasses import replace

from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec
from .metrics_models import MetricDefinition
from .models import LiveParticipant, LiveSession, PerformanceAttribution, SessionMetric
from .operating_scope import live_view


SESSION = ("project_room_id", "business_date", "actual_start_at", "actual_end_at", "planned_shift_id")
PARTICIPANT = ("session_id", "member_id", "joined_at", "left_at", "performance_share")
INTERVAL = ("session_id", "interval_start_at", "interval_end_at", "gmv", "ad_spend", "source_reference")
ATTRIBUTION = ("participant_id", "session_metric_id", "personal_gmv", "personal_gsv", "personal_ad_spend", "source_reference")
LABELS = {
    "id": "编号", "project_room_id": "项目直播间", "business_date": "业务日", "actual_start_at": "实际上播",
    "actual_end_at": "实际下播", "planned_shift_id": "来源排班", "session_id": "实播场次", "member_id": "项目成员",
    "joined_at": "参与开始", "left_at": "参与结束", "performance_share": "主播业绩份额", "employee_id": "员工",
    "role_code": "成员角色", "interval_start_at": "区间开始", "interval_end_at": "区间结束", "gmv": "区间成交金额",
    "ad_spend": "区间投放消耗", "source_reference": "来源依据", "participant_id": "实播参与段",
    "session_metric_id": "场次经营区间", "personal_gmv": "个人成交金额（GMV）", "personal_gsv": "个人 GSV", "personal_ad_spend": "个人投放消耗",
    "status_code": "状态", "revision_no": "版本", "supersedes_id": "上一版本", "correction_reason": "更正原因",
}


def live_resource(key, title, model, slug, path, inputs, extra=(), *, revise=False):
    actions = (ActionSpec("confirm", "确认", state_rule="核对最新草稿及其有效来源"),)
    outputs = ("id", *inputs, *extra, "status_code", "revision_no", "supersedes_id")
    if revise:
        actions += (ActionSpec("revise", "登记更正", allows_write=True, state_rule="从有效确认版追加有依据的更正草稿"),)
        outputs += ("correction_reason",)
    resource = form_resource(key, title, model, "/pm/" + slug, {k: LABELS[k] for k in outputs},
                             department_path=path, writable=inputs, extra_actions=actions,
                             masked=("gmv", "ad_spend", "personal_gmv", "personal_gsv", "personal_ad_spend"))
    return live_view(replace(resource, fields=tuple(replace(f, writable=True) if f.key == "correction_reason" else f
                                          for f in resource.fields)))


# 定义库由全局授权维护。场次原表连同采用的口径作为一份来源单独授权。
DEFINITION_LABELS = {"metric_code": "指标代码", "name": "指标名称", "unit_code": "标准单位",
                     "value_kind_code": "值类型", "definition_version": "口径版本", "definition_text": "口径说明"}
FUNNEL_DEFINITIONS = replace(form_resource(
    "funnel_definition", "高阶指标口径", MetricDefinition, "/pm/live-sessions",
    {"id": "编号", **DEFINITION_LABELS}, writable=DEFINITION_LABELS,
), menus=())


def session_resource():
    """场次经营原表沿用实播历史部门与本人排班的只读范围。"""
    base = live_resource("live_session", "实播场次", LiveSession, "live-sessions", ROOM_DEPT, SESSION, revise=True)
    return replace(base, fields=(*base.fields, FieldSpec("funnel_source", "高阶指标来源及映射",
                                                        FieldClass.CONTROLLED, writable=True)),
                   actions=(*base.actions, ActionSpec("register_funnel", "登记或更正高阶指标", allows_write=True,
                                                   state_rule="在当前确认的实播版本登记或更正最新来源"),
                            ActionSpec("confirm_funnel", "确认高阶指标来源", state_rule="采用当前实播的最新可确认来源")))


ROOM_DEPT = "project_room.project.department_id"
LIVE_RESOURCES = (
    session_resource(), FUNNEL_DEFINITIONS,
    live_resource("participant", "实播参与段", LiveParticipant, "participants", "session." + ROOM_DEPT,
                  PARTICIPANT, ("employee_id", "role_code"), revise=True),
    live_resource("live_interval", "场次经营区间", SessionMetric, "live-intervals", "session." + ROOM_DEPT,
                  INTERVAL, revise=True),
    live_resource("attribution", "个人业绩归因", PerformanceAttribution, "attributions",
                  "live_participant.session." + ROOM_DEPT, ATTRIBUTION, revise=True),
)
