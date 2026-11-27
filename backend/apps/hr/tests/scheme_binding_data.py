"""为跨菜单联验提供隔离品牌、两名同名成员，以及分别办理 HR 和项目的账号。"""
import secrets
from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project
from apps.pm.services.operations import record_project_member


def seed_scheme_team(admin, catalog):
    today = timezone.localdate()
    dept = Department.objects.create(code="BIND-TEAM", name="绩效绑定联验部")
    project = Project.objects.create(client=Client.objects.get(client_code="EDGE-C"), department=dept, name="绩效绑定联验品牌",
        starts_on=today, project_code="EDGE-BIND-7310", code_month=today.replace(day=1), sequence_no=7310,
        create_request_key="edge-bind-team", create_request_fingerprint="b"*64)
    for number in ("BIND-A", "BIND-B"):
        job = hire_employee(full_name="同名联验", employee_no=number, hired_on=today,
                            assignment=AssignmentDetails(dept.pk, "运营", "REGULAR"))
        record_project_member(project_id=project.pk, employee_id=job.employee_id, valid_from=today, role_code="MANAGER")
    joining = hire_employee(full_name="新到岗联验", employee_no="BIND-C", hired_on=today,
                            assignment=AssignmentDetails(dept.pk, "运营", "REGULAR"))
    credentials = {"MBOSS_E2E_BIND_JOINER":str(joining.employee_id), "MBOSS_E2E_BIND_DAY":today.isoformat()}
    for name, menu, actions in (("hr", "hr.commission_scheme", "view create"), ("pm", "pm.project", "view")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="browser_bind_"+name, password=password, department=dept,
                        department_ids=(dept.pk,), menus=(menu,), rights={"pm.project":"view", "pm.member":"view create" if name == "pm" else "view",
                        "hr.employee":"view", "hr.scheme_choice":"view create", "hr.commission_scheme":actions},
                        read_fields={"hr.employee":{"employee_id", "full_name", "employee_no"}})
        credentials["MBOSS_E2E_BIND_"+name.upper()+"_PASSWORD"] = password
    # 回查岗位只看方案名称、关联标识及本部门项目名称，无人员、佣金比例或项目菜单。
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_bind_reader", password=password,
                    department=dept, department_ids=(dept.pk,), menus=("hr.commission_scheme",),
                    rights={"hr.commission_scheme":"view", "hr.scheme_choice":"view", "pm.project":"view"},
                    read_fields={"hr.commission_scheme":{"plan_name"}, "hr.scheme_choice":{"scheme_id","project_id"},
                                 "pm.project":{"name"}})
    credentials["MBOSS_E2E_BIND_READER_PASSWORD"] = password
    return credentials
