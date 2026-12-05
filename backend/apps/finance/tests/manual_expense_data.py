"""仅用于隔离浏览器库的费用补录经办、确认会话和测试部门。"""
import secrets
from datetime import date, datetime
from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.finance.manual_expense_declaration import RESOURCE


def seed_manual_expenses(admin, catalog):
    department = Department.objects.create(code="EXP-BROWSER",name="经营费用验收部")
    month = date(2026, 11, 1)
    start = timezone.make_aware(datetime(2026, 11, 1))
    client = Client.objects.create(client_code="EXP-EDGE", code_month=month, sequence_no=9785,
        name="经营费用验收客户", create_request_key="exp-edge-client", create_request_fingerprint="a"*64)
    for sequence,code,name in ((9785,"EXP-EDGE-P","千川验收项目"),(9786,"EXP-EDGE-R","房租验收项目")):
        project = Project.objects.create(client=client, department=department, project_code=code, code_month=month,
            sequence_no=sequence, name=name, starts_on=month, create_request_key=code, create_request_fingerprint="c"*64)
        ProjectVersion.objects.create(project=project, revision_no=1, department=department, effective_from_at=start, recorded_at=start,
            department_name_snapshot=department.name, project_name_snapshot=project.name, project_status_code=project.status_code)
    credentials = {}
    for key, actions in (("entry","view create revise"),("review","view confirm")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin,catalog=catalog,username="manual_exp_"+key,password=password,
            department=department,department_ids=(department.pk,),
            rights={RESOURCE:actions, "hr.department":"view", "pm.project":"view"},menus=(RESOURCE,"hr.department"),
            company_resources=(RESOURCE,))
        credentials["MBOSS_E2E_MANUAL_EXP_"+key.upper()] = password
    return credentials
