"""项目工作区按品牌项目所属部门控制业务记录，客户及直播间基础字典为全局资源。"""

from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, ModuleSpec
from .live_declaration import LIVE_RESOURCES
from .self_gsv_declaration import SELF_GSV
from .host_report_declaration import HOST_REPORT
from .external_rank_declaration import EXTERNAL_RANK
from .revenue_board_declaration import REVENUE_BOARD
from .violation_declaration import VIOLATION, VIOLATION_ENTRY, VIOLATION_RULE
from .operating_scope import scheduled_view
from .models import Client, LiveRoom, MetricCapture, MonthlyMetric, MonthResult, Project, ProjectMember, ProjectRoom, RoleMonthBasis, Shift
from .budget_declaration import BUDGET
from .exception_declaration import EXCEPTION
from .client_delivery_declaration import DELIVERY
from .close_declaration import CLOSE
from .labor_declaration import LABOR
from .schedule_release_declaration import RELEASE
from .historical_ownership import with_frozen_department
from .workbench_specs import extend

CLIENT_WRITE = ("name", "short_name")
ROOM_WRITE = ("room_code", "name")
PROJECT_WRITE = ("client_id", "department_id", "name", "starts_on", "room_ids", "leader_id", "host_ids",
                 "target_month", "target_gsv", "target_settlement", "target_roi", "base_service_fee", "commission_rate",
                 "ends_on", "opening_status", "assessment_note", "commission_amount", "commission_note")
MEMBER_WRITE = ("project_id", "project_room_id", "employee_id", "role_code", "valid_from", "valid_to")
PROJECT_READ = {key: key for key in ("id", "project_code", "name", "client_id", "department_id", "starts_on", "status_code")}
PROJECT_READ.update(ends_on="ends_on", assessment_note="assessment_note", health_code="health_code", expected_revision_no="current_revision_no")
SHIFT_REQUIRED = ("project_room_id", "shift_code", "business_date", "planned_start_at", "planned_end_at", "host_id")
SHIFT_WRITE = (*SHIFT_REQUIRED, "second_host_id", "control_id", "host_share_percent", "second_host_share_percent")
READING_MONEY = ("gmv", "ad_spend", "gsv")
READING_WRITE = ("project_room_id", "business_date", "captured_at", *READING_MONEY)
READING_FIELDS = {
    "id": "编号", "project_id": "项目", "project_room_id": "项目直播间", "business_date": "业务日",
    "captured_at": "采集时间", "gmv": "成交金额", "ad_spend": "广告消耗", "gsv": "净成交金额", "status_code": "状态",
}
MONTH_FIELDS = {"id": "编号", "project_id": "项目", "period_month": "所属月份", "revision_no": "确认版本",
                "requires_source_review": "待复核"}
METRIC_FIELDS = {
    **MONTH_FIELDS, "project_name": "月报项目名称", "department_name": "月报所属部门",
    "total_gmv": "总成交金额", "total_ad_spend": "总广告消耗", "final_gsv": "确认 GSV",
    "implied_refund_rate": "退款率", "live_duration_seconds": "实播时长（秒）",
    "source_record_key": "来源单号", "source_line_key": "来源行号",
}
RESULT_MONEY = {"selected_income_amount": "采用收入", "business_cost": "主营业务成本", "labor_cost": "人工成本",
                "management_cost": "管理费用", "sales_expense": "销售费用", "total_cost": "总成本", "profit_amount": "利润"}
RESULT_HISTORY = {"project_name": "project_version.project_name_snapshot",
                  "department_name": "project_version.department_name_snapshot", "grade_code": "project_version.grade_code"}
RESULT_FIELDS = {**MONTH_FIELDS, "project_name": "月结项目名称", "department_name": "月结归属部门",
                 "grade_code": "月结项目等级", "result_basis_code": "月结依据", "income_basis_code": "收入口径", **RESULT_MONEY}

# 单据从项目档案办理；确认和明读原单分别授权，历史版本使用当时项目部门。
ROLE_BASIS = replace(form_resource("role_month_basis", "人员月度业绩归属", RoleMonthBasis, "/pm/projects",
    {"id":"归属单编号","facts":"人员及归属依据","note":"确认说明"}, department_path="department_id",
    masked=("facts",), writable=("facts","note"), extra_actions=(
        ActionSpec("confirm","确认月度归属",allows_write=True,is_sensitive=True,
                   state_rule="可核对的本月角色名单及当前确认原单，变动后须重新预览"),)), menus=())
ROLE_BASIS = replace(ROLE_BASIS, actions=tuple(action for action in ROLE_BASIS.actions if action.key!="create"))

MODULE = ModuleSpec("pm", "项目管理", tuple(map(extend, (
    form_resource("client", "客户", Client, "/pm/clients", {
        "id": "编号", "client_code": "客户编码", "name": "客户名称", "short_name": "客户简称",
    }, writable=CLIENT_WRITE),
    form_resource("room", "直播间", LiveRoom, "/pm/rooms", {
        "id": "编号", "room_code": "房间号", "name": "房间名称", "external_room_key": "平台房间号",
    }, writable=ROOM_WRITE),
    form_resource("project", "品牌项目", Project, "/pm/projects", {
        "id": "编号", "client_id": "客户", "department_id": "归属部门", "project_code": "项目编码",
        "name": "项目名称", "starts_on": "开始日期", "status_code": "状态", "room_ids": "直播间",
        "leader_id": "负责人", "host_ids": "主播", "target_month": "目标月份", "target_gsv": "GSV 目标",
        "target_settlement": "结算目标", "target_roi": "ROI 目标", "base_service_fee": "基础服务费",
        "commission_rate": "佣金比例", "commission_amount": "佣金金额", "commission_note": "佣金约定",
        "ends_on": "项目结束日期", "opening_status": "建档状态", "assessment_note": "考核标准", "health_code": "生效健康灯",
    }, department_path="department_id", writable=PROJECT_WRITE),
    form_resource("project_room", "项目直播间", ProjectRoom, "/pm/project-rooms", {
        "id": "关联编号", "project_id": "项目", "room_id": "房间", "valid_from": "生效日", "valid_to": "结束日",
    }, department_path="project.department_id"),
    form_resource("member", "直播间成员", ProjectMember, "/pm/members", {
        "id": "编号", "project_id": "项目", "project_room_id": "项目直播间", "employee_id": "员工", "role_code": "角色",
        "valid_from": "生效日", "valid_to": "结束日",
    }, department_path="project.department_id", writable=MEMBER_WRITE),
    scheduled_view(with_frozen_department(form_resource("shift", "项目排班", Shift, "/pm/shifts", {
        "id": "编号", "project_room_id": "项目直播间", "shift_code": "班次", "business_date": "业务日",
        "planned_start_at": "计划开始", "planned_end_at": "计划结束", "host_id": "当班主播", "status_code": "状态",
        "second_host_id": "第二名主播", "control_id": "场控", "host_share_percent": "主播计划份额（%）",
        "second_host_share_percent": "第二名主播计划份额（%）",
    }, department_path="project_room.project.department_id", writable=SHIFT_WRITE), "project_version.department_id"),
        "pk", ("HOST", "CONTROL")),
    form_resource("reading", "经营读数", MetricCapture, "/pm/readings", READING_FIELDS,
                  department_path="project.department_id", writable=READING_WRITE, masked=READING_MONEY,
                  extra_actions=(ActionSpec("confirm", "确认读数", state_rule="可确认的直播间日时点读数草稿"),)),
    form_resource("month_metric", "月度经营指标", MonthlyMetric, "/pm/monthly-metrics", METRIC_FIELDS,
                  department_path="project_version.department_id",
                  masked=("total_gmv", "total_ad_spend", "final_gsv", "implied_refund_rate")),
    form_resource("month_result", "项目月结", MonthResult, "/pm/month-results", RESULT_FIELDS,
                  department_path="project_version.department_id", masked=RESULT_MONEY),
))) + LIVE_RESOURCES + (ROLE_BASIS, LABOR, CLOSE, BUDGET, RELEASE, VIOLATION, VIOLATION_ENTRY, VIOLATION_RULE, HOST_REPORT, EXTERNAL_RANK, REVENUE_BOARD, SELF_GSV, EXCEPTION, DELIVERY), sort_order=20)
