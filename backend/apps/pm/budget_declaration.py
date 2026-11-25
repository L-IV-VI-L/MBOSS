"""项目月预算沿用项目归属，查阅、填报、更正、确认分别授权。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import MonthlyTarget

RESOURCE = "pm.monthly_target"
AMOUNTS = ("target_gsv", "target_settlement", "target_roi")
CREATE = ("project_id", "period_month", *AMOUNTS)
REVISE = (*AMOUNTS, "change_reason")
FIELDS = {"id": "预算编号", "project_id": "项目", "project_name": "项目名称", "period_month": "目标月份",
          "revision_no": "预算版本", "status_code": "登记状态", "is_effective": "当月采用版本",
          "target_gsv": "GSV 目标（元）", "target_settlement": "结款目标（元）", "target_roi": "ROI 目标（倍）",
          "change_reason": "更正原因", "supersedes_id": "上一版本编号", "submitted_on": "登记日期",
          "confirmed_at": "确认时间", "budget_rule": "预算分解方式", "daily_breakdown": "每日分解明细"}
BUDGET = form_resource("monthly_target", "项目月预算", MonthlyTarget, "/pm/monthly-targets", FIELDS,
    department_path="project.department_id", writable=(*CREATE, "change_reason"), masked=AMOUNTS,
    extra_actions=(ActionSpec("revise", "更正月预算", allows_write=True, state_rule="基于当前版本登记更正草稿"),
                   ActionSpec("confirm", "确认月预算", state_rule="核对月度目标并确认当前草稿")))
