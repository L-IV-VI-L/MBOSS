"""项目排班发布按品牌项目所属部门授权，已发布批次按版本回看。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import ScheduleRelease
from .historical_ownership import with_frozen_department


RESOURCE = "pm.schedule_release"
CREATE = ("project_id", "date_from", "date_to", "shift_revisions")
FIELDS = {
    "id": "发布编号", "project_id": "品牌项目", "project_name": "项目名称",
    "date_from": "首个业务日", "date_to": "末个业务日", "shift_revisions": "班次与修订版本",
    "revision_no": "发布版本", "published_at": "发布时间", "publish_note": "发布备注",
}
RELEASE = form_resource(
    "schedule_release", "排班发布", ScheduleRelease, "/pm/schedule-releases", FIELDS,
    department_path="project.department_id", writable=(*CREATE, "publish_note"),
    extra_actions=(ActionSpec("republish", "重新发布", allows_write=True, state_rule="基于原批次版本发布"),),
)
RELEASE = with_frozen_department(RELEASE, "published_department_id")
