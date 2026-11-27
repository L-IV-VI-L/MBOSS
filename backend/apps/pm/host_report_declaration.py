"""主播实播时长查询按参与段的已确认项目部门或本人身份授权。"""
from dataclasses import replace

from django.db.models import Q
from apps.rbac.services.business_resources import form_resource
from .models import LiveParticipant
from .operating_scope import related_view


RESOURCE = "pm.host_report"
FIELDS = {"employee_id": "员工编号", "employee_name": "主播姓名", "employment_type": "业务日用工类型",
          "business_date": "业务日期", "project_name": "历史项目名称", "department_name": "历史项目部门",
          "live_hours": "实播总时长（小时）", "segment_count": "参与段数"}
_spec = form_resource("host_report", "主播数据查询", LiveParticipant, "/pm/host-report", FIELDS,
                      department_path="session.project_version.department_id")
HOST_REPORT = related_view(
    replace(_spec, fields=tuple(replace(field, is_sensitive=field.key in {"employee_name", "live_hours"})
                                for field in _spec.fields)),
    lambda user_id: Q(employee__account_id=user_id, role_code="HOST"),
)
