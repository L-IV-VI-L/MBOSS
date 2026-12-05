"""人工分摊原单样本，用于核对按项目数、实播时长及手工金额的计量口径。"""
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.hr.services.payroll_crypto import seal_payroll_payload
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch


def seed_labor_basis(admin, catalog):
    """两个本部品牌、一个外部品牌，各种原单共用真实确认和字段投影服务。"""
    month = date(2026, 8, 1)
    when = datetime(2026, 8, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    team = Department.objects.create(code="LB-LOCAL", name="人工分摊演练部")
    other = Department.objects.create(code="LB-OTHER", name="外部演练部")
    brand = Client.objects.create(client_code="LB-CLIENT", name="人工分摊样例客户", code_month=month,
        sequence_no=9811, create_request_key="labor-basis-client", create_request_fingerprint="a"*64)
    projects = []
    for index, (label, department) in enumerate((("甲", team), ("乙", team), ("外部", other)), 1):
        project = Project.objects.create(client=brand, department=department, name=f"均摊{label}品牌",
            project_code=f"LB-{index}", starts_on=month, code_month=month, sequence_no=9811+index,
            create_request_key=f"labor-basis-{index}", create_request_fingerprint="b"*64)
        ProjectVersion.objects.create(project=project, revision_no=1, department=department,
            department_name_snapshot=department.name, project_name_snapshot=project.name,
            project_status_code=project.status_code, effective_from_at=when, recorded_at=when)
        projects.append(project)

    def employee_cost(label, amount, department):
        employee = Employee.objects.create(full_name="样例"+label)
        encrypted, version = seal_payroll_payload({"cost_amount": amount}, purpose="employee-month-cost",
            identity=[employee.pk, month.isoformat(), 1])
        cost = EmployeeMonthCost.objects.create(employee=employee, department=department, period_month=month,
            cost_basis_code="TEST", input_manifest_digest="c"*64, amount_ciphertext=encrypted, key_version=version,
            status_code="CONFIRMED", confirmed_at=timezone.now())
        return cost

    def confirm(group, label, amount, department, lines):
        cost = employee_cost(label, amount, department)
        batch = record_labor_allocation_batch(batch_code="LB-"+group, period_month=month, rule_version="SAMPLE-V1",
            coverage_code="DEPARTMENT", department_id=department.pk, sources=[{"employee_month_cost_id":cost.pk,
            "personnel_group_code":group, "basis_note":"核对已确认的目的项目和分母", "destinations":lines}])
        confirm_labor_allocation_batch(batch.pk)

    for group, label, amount, method, weights in (
        ("CONTROLLER","场控","1200.00","PROJECT_COUNT",(1, 1)),
        ("DEPT_MANAGER","经理","2000.00","DEPT_PROJECT_COUNT",(1, 1)),
        ("HOST","主播","1200.00","LIVE_TIME",(90, 270)),
    ):
        confirm(group, label, amount, team, [{"project_id":project.pk, "method_code":method,
            "numerator":str(weight), "denominator":str(sum(weights))} for project, weight in zip(projects, weights)])
    confirm("MANAGEMENT", "外部管理", "123.45", other,
            [{"project_id":projects[2].pk, "method_code":"MANUAL", "allocated_amount":"123.45"}])

    # 待办来源与前面的已确认分摊独立，便于从正式入口核对并确认。
    for label, role, second_start in (("整月内容","CONTENT",1),("月中场控","CONTROL",20),("选部门经理","MANAGER",1)):
        cost = employee_cost(label, "1200.00", team)
        for project, day in zip(projects[:2],(1,second_start)):
            ProjectMember.objects.create(project=project,employee_id=cost.employee_id,role_code=role,
                valid_from=month.replace(day=day),status_code="CONFIRMED",confirmed_at=when)
    credentials = {}
    for username, departments, rights, fields in (
        ("management_writer",[team.pk],{"pm.labor_share":"view manage_share","pm.project":"view","hr.employee_cost":"view"},None),
        ("labor_writer",[team.pk],{"pm.labor_share":"view count_share","pm.project":"view","hr.employee_cost":"view"},None),
        ("labor_reader", [team.pk], {"pm.labor_share":"view", "pm.project":"view"}, None),
        ("labor_weights", [team.pk, other.pk], {"pm.labor_share":"view"},
         {"pm.labor_share":{"employee_name","project_name","numerator","denominator"}}),
    ):
        password = secrets.token_urlsafe(24)+"Aa1!"
        create_operator(admin=admin, catalog=catalog, username=username, password=password, department=team,
            department_ids=departments, rights=rights, menus=("pm.labor_share",), read_fields=fields)
        credentials["MBOSS_E2E_"+username.upper()+"_PASSWORD"] = password
    return credentials
