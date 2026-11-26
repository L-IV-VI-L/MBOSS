"""项目人员业绩为只读报表，报表归属与品牌项目部门一致。"""
from dataclasses import replace

from apps.pm.models import Project
from apps.rbac.services.business_resources import form_resource


RESOURCE = "hr.achievement"
FIELDS = {"id":"项目编号", "project_name":"品牌项目", "employee_name":"员工", "positions":"历史岗位",
          "roles":"项目角色", "personal_gsv":"个人 GSV", "roi":"投产", "attendance":"出勤",
          "rank":"主播 GSV 名次"}
PRIVATE = {"personal_gsv", "roi", "attendance", "rank"}
_spec = form_resource("achievement", "项目人员业绩", Project, "/hr/achievements", FIELDS,
                      department_path="department_id", masked=PRIVATE)
ACHIEVEMENT = replace(_spec, fields=tuple(replace(f,is_sensitive=f.key in PRIVATE) for f in _spec.fields))
