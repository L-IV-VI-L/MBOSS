"""在随机联验库准备转出、转入两个部门与三个普通岗位，不借用部门名称判断权限。"""

import secrets
from datetime import timedelta

from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectVersion


def seed_transfer_browser(admin, catalog):
    now = timezone.now()
    start = timezone.localdate() - timedelta(days=9)
    month = start.replace(day=1)
    source = Department.objects.create(code="TRANSFER-A", name="转出样例部")
    target = Department.objects.create(code="TRANSFER-B", name="转入样例部")
    client = Client.objects.create(
        client_code="TRANSFER-C",
        code_month=month,
        sequence_no=94101,
        name="转部门样例客户",
        create_request_key="transfer-demo-client",
        create_request_fingerprint="c" * 64,
    )
    project = Project.objects.create(
        client=client,
        department=source,
        project_code="TRANSFER-P",
        code_month=month,
        sequence_no=94101,
        name="转部门联验项目",
        starts_on=start,
        create_request_key="transfer-demo-project",
        create_request_fingerprint="p" * 64,
    )
    ProjectVersion.objects.create(
        project=project,
        revision_no=1,
        department=source,
        department_name_snapshot=source.name,
        project_name_snapshot=project.name,
        project_status_code=project.status_code,
        effective_from_at=now - timedelta(days=9),
        recorded_at=now,
    )
    creds = {}
    for key, departments in (
        ("manager", (source.pk, target.pk)),
        ("reviewer", (source.pk, target.pk)),
        ("one_side", (source.pk,)),
    ):
        password = secrets.token_urlsafe(24) + "Aa1!"
        user = create_operator(
            admin=admin,
            catalog=catalog,
            username="transfer_" + key,
            password=password,
            department=source,
            department_ids=departments,
            menus=("pm.project", "hr.department"),
            rights={
                "pm.project": "view propose_transfer approve_transfer reject_transfer",
                "hr.department": "view",
            },
        )
        if key == "manager":
            job = hire_employee(
                full_name="转部门样例部门经理",
                employee_no="TRANSFER-M",
                hired_on=start,
                assignment=AssignmentDetails(source.pk, "运营", Assignment.EmploymentType.REGULAR),
            )
            Employee.objects.filter(pk=job.employee_id).update(account=user)
            ProjectMember.objects.create(
                project=project,
                employee_id=job.employee_id,
                role_code="MANAGER",
                role_name_snapshot="部门经理",
                valid_from=start,
                status_code="CONFIRMED",
                confirmed_at=now,
            )
        creds["MBOSS_E2E_TRANSFER_" + key.upper()] = password
    return creds
