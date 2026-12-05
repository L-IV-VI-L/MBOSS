"""七个有部门范围的经办岗位与一个只读岗位，供报销原单的工作台验收使用。"""
from datetime import date
import json
import secrets

from django.db import transaction
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.account_binding import bind_employee_account
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.rbac.services.policy import for_user


ROLES = ("项目经理", "运营", "部门经理", "人力资源经理", "行政", "副总经理", "总经理", "只读")


def seed_reimbursement_roles(admin, catalog, *, dept=None, prefix="QA-RB-EDGE"):
    if dept is None:
        dept = Department.objects.create(code=prefix, name="报销授权验收部")
        # 人选多于下拉框首屏，报销人须通过可见工号查找，同名者仍可区分。
        for index in range(18):
            hire_employee(full_name="报销验收同名员工", employee_no=f"{prefix}-EX-{index}",
                          hired_on=date(2026, 10, 1), assignment=AssignmentDetails(dept.pk, "运营", "REGULAR"))
    outside = Department.objects.create(code=prefix+"-OUT", name="报销验收范围外·"+prefix)
    access = {}
    for index, title in enumerate(ROLES, start=1):
        username = f"{prefix.lower().replace('-', '_')}_{index}"
        password = secrets.token_urlsafe(24) + "Aa1!"
        resource = "finance.reimbursement"
        user = create_operator(admin=admin, catalog=catalog, username=username, password=password,
            department=dept, department_ids=(dept.pk,), menus={resource, "hr.department"},
            rights={resource:"view" if title == "只读" else "view create submit",
                    "hr.department":"view", "hr.employee":"view"})
        number = f"{prefix}-{index}"
        with transaction.atomic():
            job = hire_employee(full_name="报销验收·"+title, employee_no=number, hired_on=date(2026, 10, 1),
                                assignment=AssignmentDetails(dept.pk, title, "REGULAR"), actor_id=admin.pk)
            bind_employee_account(for_user(admin), job, {"account_id":user.pk, "expected_account_id":None})
        access[title] = {"username":username, "password":password, "number":number}
    return {"MBOSS_E2E_REIM_ROLES": json.dumps(access, ensure_ascii=False),
            "MBOSS_E2E_REIM_DEPT": dept.name, "MBOSS_E2E_REIM_OUTSIDE": str(outside.pk)}
