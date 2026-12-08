"""新建单独 QA 部门、两品牌及普通项目人工经办账号，凭证仅返回给验收进程。"""

from datetime import date
import secrets

from django.db import transaction
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.hr.services.payroll_crypto import seal_payroll_payload
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember


@transaction.atomic
def _business_example(tag):
    """成本原单、任期与项目在同一事务完成。"""
    month = date(2024, 3, 1)
    seq = 100_000 + secrets.randbelow(900_000_000)
    dept = Department.objects.create(code="QA-MR-" + tag, name="测试多岗成本部 " + tag)
    customer = Client.objects.create(
        client_code="QA-MR-" + tag,
        name="测试客户 " + tag,
        code_month=month,
        sequence_no=seq,
        create_request_key="qa-multi-" + tag,
        create_request_fingerprint="a" * 64,
    )
    employee = Employee.objects.create(full_name="测试兼岗 " + tag)
    encrypted, key = seal_payroll_payload(
        {"cost_amount": "1200.01"}, purpose="employee-month-cost", identity=[employee.pk, month.isoformat(), 1]
    )
    cost = EmployeeMonthCost.objects.create(
        employee=employee,
        department=dept,
        period_month=month,
        input_manifest_digest="d" * 64,
        cost_basis_code="QA",
        amount_ciphertext=encrypted,
        key_version=key,
        status_code="CONFIRMED",
        confirmed_at=timezone.now(),
    )
    projects = []
    for n, roles in enumerate((("CONTENT",), ("CONTENT", "CONTROL"))):
        code = "QA-MR-" + tag + str(n)
        p = Project.objects.create(
            client=customer,
            department=dept,
            project_code=code,
            name="测试多岗" + "甲乙"[n] + " " + tag,
            starts_on=month,
            code_month=month,
            sequence_no=seq + n,
            create_request_key=code,
            create_request_fingerprint="b" * 64,
        )
        projects.append(p)
        for role in roles:
            ProjectMember.objects.create(
                project=p,
                employee=employee,
                role_code=role,
                valid_from=month,
                status_code="CONFIRMED",
                confirmed_at=timezone.now(),
            )
    return dept, cost, projects


def seed_multirole(admin, catalog):
    """返回 MBOSS_E2E_MULTI_*，权限管理操作使用各自独立的持久事务。"""
    tag = secrets.token_hex(4)
    dept, cost, projects = _business_example(tag)
    username = "qa_multi_" + tag
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(
        admin=admin,
        catalog=catalog,
        username=username,
        password=password,
        department=dept,
        department_ids=[dept.pk],
        rights={"pm.labor_share": "view count_share", "hr.employee_cost": "view", "pm.project": "view"},
        menus=("pm.labor_share",),
    )
    return {
        "MBOSS_E2E_MULTI_USER": username,
        "MBOSS_E2E_MULTI_PASSWORD": password,
        "MBOSS_E2E_MULTI_COST_ID": str(cost.pk),
        "MBOSS_E2E_MULTI_A": projects[0].name,
        "MBOSS_E2E_MULTI_B": projects[1].name,
    }
