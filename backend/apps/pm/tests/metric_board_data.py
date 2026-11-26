"""两部门、两品牌、22 份已确认月报，用于检验看板跨页汇总与历史部门权限。"""
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric


def seed_metric_board(admin, catalog):
    """只在隔离验收库创建普通经营账号，两个部门的原单金额可手工复算。"""
    start = date(2026, 1, 1)
    when = datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    client = Client.objects.create(client_code="BOARD-CLIENT", code_month=start, sequence_no=9761,
        name="看板样例客户", create_request_key="board-client", create_request_fingerprint="a"*64)
    departments = []
    for number, label, gmv, gsv in ((1, "甲", "100.100001", "75"), (2, "乙", "200.200002", "150")):
        department = Department.objects.create(code=f"BOARD-{number}", name=f"看板{label}部")
        departments.append(department.pk)
        project = Project.objects.create(client=client, department=department, starts_on=start,
            name=f"看板{label}品牌", project_code=f"BOARD-{number}", code_month=start, sequence_no=9761+number,
            create_request_key=f"board-project-{number}", create_request_fingerprint="b"*64)
        version = ProjectVersion.objects.create(project=project, revision_no=1, department=department,
            department_name_snapshot=department.name, project_name_snapshot=project.name,
            project_status_code=project.status_code, effective_from_at=when, recorded_at=when)
        for month in range(1, 12):
            metric = record_monthly_metric(project_id=project.pk, project_version_id=version.pk,
                period_month=start.replace(month=month), source_system_code="MANUAL",
                source_record_key=f"BOARD-{number}-{month}", source_version_key="1", source_line_key="ROOT",
                live_duration_seconds=3600, total_gmv=gmv, final_gsv=gsv, gsv_confirmation_note="样例月报已核对",
                input_manifest={})
            confirm_monthly_metric(metric.pk)
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="board_operator", password=password,
        department=Department.objects.get(pk=departments[0]), department_ids=departments,
        rights={"pm.month_metric":"view"}, menus=("pm.month_metric",))
    return {"MBOSS_E2E_BOARD_PASSWORD":password}
