"""项目健康灯联验。两个普通账号的项目角色及生效区间均有实际记录。"""
import secrets
from datetime import timedelta

from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectVersion


def seed_health_browser(admin, catalog):
    now = timezone.now()
    start = timezone.localdate() - timedelta(days=7)
    month = start.replace(day=1)
    department = Department.objects.create(code="HEALTH-DEMO", name="健康灯联验部")
    client = Client.objects.create(client_code="HEALTH-C", code_month=month, sequence_no=94001, name="健康灯样例客户",
                                   create_request_key="health-demo-client", create_request_fingerprint="c"*64)
    project = Project.objects.create(project_code="HEALTH-P", code_month=month, sequence_no=94001,
        name="健康灯复核样例", starts_on=start, department=department, client=client,
        create_request_key="health-demo-project", create_request_fingerprint="p"*64)
    ProjectVersion.objects.create(project=project, revision_no=1, department=department, department_name_snapshot=department.name,
        project_name_snapshot=project.name, project_status_code=project.status_code,
        effective_from_at=now-timedelta(days=7), recorded_at=now)
    credentials = {}
    for key, role, label in (("lead","PROJECT_LEAD","项目负责人"), ("manager","MANAGER","部门经理")):
        password = secrets.token_urlsafe(24)+"Aa1!"
        user = create_operator(admin=admin, catalog=catalog, username="health_"+key, password=password,
            department=department, department_ids=(department.pk,), menus=("pm.project",),
            rights={"pm.project":"view propose_health approve_health reject_health register_sales_expense"})
        job = hire_employee(full_name="健康灯"+label, employee_no="HL-"+key, hired_on=start,
                            assignment=AssignmentDetails(department.pk,label,Assignment.EmploymentType.REGULAR))
        Employee.objects.filter(pk=job.employee_id).update(account=user)
        ProjectMember.objects.create(project=project, employee_id=job.employee_id, role_code=role, role_name_snapshot=label,
                                     valid_from=start, status_code="CONFIRMED", confirmed_at=now)
        credentials["MBOSS_E2E_HEALTH_"+key.upper()+"_PASSWORD"] = password
    return credentials
