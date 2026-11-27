"""收入看板和结算原单分别授权，均沿用确认时的部门。"""
from apps.rbac.services.business_resources import form_resource
from .finance_input_models import SettlementFeedback
from .historical_ownership import with_frozen_department


RESOURCE = "pm.revenue_board"
FIELDS = {
    "id": "结算记录编号", "period_month": "业务归属月", "project_id": "项目编号", "project_name": "业务月项目名称",
    "department_name": "结算归属部门", "project_status": "业务月项目状态",
    "settlement_no": "结算单号", "recognized_income": "已确认收入",
}
REVENUE_BOARD = with_frozen_department(form_resource(
    "revenue_board", "项目收入看板", SettlementFeedback, "/pm/revenue-board", FIELDS,
    department_path="project.department_id", masked=("recognized_income",),
), "confirmed_department_id")
