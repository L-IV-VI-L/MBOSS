"""为花名册关联项目实操准备单部门、无项目菜单的 HR 账号和两个品牌。"""
from datetime import timedelta
import secrets

from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, Project, ProjectRoom
from apps.pm.services.operations import record_project_member


def seed_roster_projects(admin, catalog):
    """两类角色分别演练项目管理与直播间参与，其他部门项目不可见。"""
    dept = Department.objects.create(code="HR-LINK", name="花名册关联联验部")
    today = timezone.localdate()
    hire_employee(full_name="关联项目样本", hired_on=today, employee_no="EDGE-HR-LINK",
                  assignment=AssignmentDetails(dept.pk, "运营", "REGULAR"))
    # 待入职主播的第二项安排晚于入职日，详情可查，首日项目筛选应区分两者。
    first_day = today + timedelta(days=7)
    future = hire_employee(full_name="待入职项目样本", hired_on=first_day, employee_no="EDGE-HR-UPCOMING",
                           assignment=AssignmentDetails(dept.pk, "主播", "REGULAR"))
    client = Client.objects.get(client_code="EDGE-C")
    for n, name in enumerate(("关联演练甲","关联演练乙"), start=2801):
        project = Project.objects.create(client=client, department=dept, name=name, starts_on=today,
            project_code=f"EDGE-LINK-{n}", code_month=today.replace(day=1), sequence_no=n,
            create_request_key=f"edge-link-{n}", create_request_fingerprint="a"*64)
        if n == 2801:
            record_project_member(project_id=project.pk, employee_id=future.employee_id, role_code="MANAGER", valid_from=first_day)
        else:
            room = LiveRoom.objects.create(name="关联演练直播间", room_code="EDGE-HR-LINK")
            link = ProjectRoom.objects.create(project=project, room=room, valid_from=today,
                                              status_code="CONFIRMED", confirmed_at=timezone.now())
            record_project_member(project_id=project.pk, project_room_id=link.pk, employee_id=future.employee_id,
                                  role_code="HOST", valid_from=first_day+timedelta(days=2), valid_to=first_day+timedelta(days=5))
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_hr_links", password=password, department=dept,
                    department_ids=(dept.pk,), menus=("hr.employee",), rights={"hr.employee":"view",
                    "pm.project":"view", "pm.member":"view create", "pm.project_room":"view", "pm.room":"view"})
    return {"MBOSS_E2E_HR_LINKS_PASSWORD":password}
