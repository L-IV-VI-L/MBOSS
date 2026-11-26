"""同一名经理分管两项目的联验数据。每个项目有自己的负责人任期。"""

import secrets
from datetime import timedelta

from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectVersion


def seed_management_browser(admin, catalog):
    start = timezone.localdate() - timedelta(days=9)
    now = timezone.now()
    month = start.replace(day=1)
    department = Department.objects.create(code="TEAM-HIER", name="分管项目联验部")
    client = Client.objects.create(
        client_code="TEAM-C",
        code_month=month,
        sequence_no=94201,
        name="分管项目样例客户",
        create_request_key="hierarchy-client",
        create_request_fingerprint="c" * 64,
    )
    staff = {}
    for key, name in (
        ("mgr", "分管样例经理"),
        ("first", "甲原负责人"),
        ("next", "甲新负责人"),
        ("second", "乙负责人"),
        ("host", "共用样例主播"),
    ):
        job = hire_employee(
            full_name=name,
            employee_no="TEAM-" + key,
            hired_on=start,
            assignment=AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR),
        )
        staff[key] = job.employee_id
    for index, (key, name, lead) in enumerate((("A", "分管甲项目", "first"), ("B", "分管乙项目", "second"))):
        project = Project.objects.create(
            project_code="TEAM-" + key,
            code_month=month,
            sequence_no=94201 + index,
            client=client,
            name=name,
            department=department,
            starts_on=start,
            create_request_key="hierarchy-" + key,
            create_request_fingerprint="a" * 64,
        )
        ProjectVersion.objects.create(
            project=project,
            revision_no=1,
            department=department,
            department_name_snapshot=department.name,
            project_name_snapshot=name,
            project_status_code=project.status_code,
            effective_from_at=now - timedelta(days=9),
            recorded_at=now,
        )
        roles = [(lead, "PROJECT_LEAD", "项目负责人"), ("host", "HOST", "主播")]
        if key == "B":
            roles.append(("mgr", "PROJECT_MANAGER", "项目经理"))
        for person, code, title in roles:
            ProjectMember.objects.create(
                project=project,
                employee_id=staff[person],
                role_code=code,
                role_name_snapshot=title,
                valid_from=start,
                status_code="CONFIRMED",
                confirmed_at=now,
            )
    password = secrets.token_urlsafe(24) + "Aa1!"
    rights = {
        "pm.project": "view roster",
        "pm.member": "view create replace end",
        "hr.employee": "view",
        "hr.department": "view",
    }
    create_operator(
        admin=admin,
        catalog=catalog,
        username="team_supervisor_test",
        password=password,
        department=department,
        department_ids=(department.pk,),
        menus=tuple(rights),
        rights=rights,
    )
    return {"MBOSS_E2E_PROJECT_MANAGER_OPERATOR": password}
