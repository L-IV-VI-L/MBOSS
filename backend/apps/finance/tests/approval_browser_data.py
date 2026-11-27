"""为真实工作台准备四个分别签审的岗位、一名申请人及同部门草稿。"""
from datetime import date
import secrets

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.reimbursements import record_reimbursement
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department


def seed_approval_inbox(admin, catalog):
    """浏览器办理四级签审，另用两张草稿验证数量相同时待办内容的变化。"""
    dept = Department.objects.create(code="FIN11-EDGE", name="签审演练部")
    job = hire_employee(full_name="签审样本员工", employee_no="FIN11-EDGE", hired_on=date(2026, 9, 1),
                        assignment=AssignmentDetails(dept.pk, "经办人", Assignment.EmploymentType.REGULAR))
    resource = "finance.reimbursement"
    credentials = {}
    for role, actions in (("applicant", "view submit withdraw"), ("dept", "view dept_approve"),
                          ("lead", "view lead_approve send_back"), ("finance", "view finance_approve"),
                          ("general", "view general_approve")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        user = create_operator(admin=admin, catalog=catalog, username="browser_fin11_" + role,
                               password=password, department=dept, department_ids=(dept.pk,),
                               rights={resource: actions}, menus={resource})
        credentials["MBOSS_E2E_FIN11_" + role.upper() + "_PASSWORD"] = password
        if role == "applicant":
            for voucher in ("FIN11-APPROVE", "FIN11-DRAFT", "FIN11-SWAP"):
                record_reimbursement(company_name="签审演练主体", department_id=dept.pk, applicant_id=job.employee_id,
                    reimbursement_date=date(2026, 11, 20), voucher_no=voucher, attachment_count=0,
                    request_key="edge-" + voucher, actor_id=user.pk,
                    lines=[{"category_code":"MANAGEMENT", "subcategory_code":"TRAVEL", "amount":"12.34"}])
    payroll = Department.objects.get(code="BROWSER-PAY")
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_fin09_forms", password=password,
                    department=dept, department_ids=(payroll.pk, dept.pk), menus={resource, "hr.department"},
                    rights={resource: "view create", "hr.department": "view", "hr.employee": "view"})
    credentials["MBOSS_E2E_FIN09_PASSWORD"] = password
    return credentials
