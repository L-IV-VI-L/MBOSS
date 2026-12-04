"""员工本人登记和部门复核使用独立动作，项目归属沿用实播日快照。"""

from dataclasses import replace

from django.db.models import Q
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec, Ownership
from .models import LiveParticipant

RESOURCE = "pm.self_gsv"
WRITE = ("before", "after", "screenshot")
FIELDS = {
    "id": "实际参与段", "segment": "项目、直播间、参与人、业务时段及复核用经营区间编号和起止时刻", "before": "上播前 GSV",
    "after": "下播后 GSV", "screenshot": "读数截图", "registration": "登记版本和复核状态",
}
_base = form_resource(
    "self_gsv", "个人 GSV 登记", LiveParticipant, "/pm/self-gsv", FIELDS,
    department_path="session.project_version.department_id", writable=WRITE, masked=("before", "after"),
    extra_actions=(ActionSpec("review", "复核本人登记并确认归因", state_rule="其他经办人核对当前已提交版本"),
                   ActionSpec("confirm_duty_gsv", "部门经理确认直播交接 GSV", state_rule="核准实播段及两端含异常交易读数")),
)
SELF_GSV = replace(
    _base, ownership_key="pm.personal_gsv.participant_employee_and_frozen_department.v1",
    scopes=_base.scopes | {"SELF"},
    adapter=replace(_base.adapter, owner_filter=lambda uid: Q(employee__account_id=uid),
                    object_context=lambda p: Ownership(owner_user_id=p.employee.account_id,
                                                       department_id=p.session.project_version.department_id)),
)
