"""主播实播时长查询按参与段的已确认项目部门或本人身份授权。"""
from dataclasses import replace

from django.db.models import Q
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import LiveParticipant
from .operating_scope import related_view


RESOURCE = "pm.host_report"
FIELDS = {"employee_id": "员工编号", "employee_name": "主播姓名", "employment_type": "业务日用工类型",
          "business_date": "业务日期", "project_name": "历史项目名称", "department_name": "历史项目部门",
          "live_hours": "实播总时长（小时）", "segment_count": "参与段数", "personal_gmv":"个人成交金额",
          "hourly_gmv":"小时均成交金额", "hourly_rank":"小时均成交排名", "coverage":"参播时段归因覆盖",
          "employment_group":"全职或兼职归类", "work_type_evidence":"用工归类材料索引", "expected_revision_no":"当前核验版本"}
_spec = form_resource("host_report", "主播数据查询", LiveParticipant, "/pm/host-report", FIELDS,
                      department_path="session.project_version.department_id", extra_actions=(
                          ActionSpec("verify_employment","核验主播用工归类",allows_write=True,is_sensitive=True,
                                     state_rule="按参播当日唯一任职及项目部门追加核验版本"),))
HOST_REPORT = related_view(
    replace(_spec, fields=tuple(replace(field, writable=field.key in {"employment_group","work_type_evidence","expected_revision_no"},
                                        is_sensitive=field.key in {"employee_name", "live_hours", "personal_gmv", "hourly_gmv", "hourly_rank", "coverage","work_type_evidence","employment_group"})
                                for field in _spec.fields)),
    lambda user_id: Q(employee__account_id=user_id, role_code="HOST"),
)
