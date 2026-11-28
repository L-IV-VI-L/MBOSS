"""仅用于隔离浏览器库的费用补录经办、确认会话和测试部门。"""
import secrets
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.org.models import Department
from apps.finance.manual_expense_declaration import RESOURCE


def seed_manual_expenses(admin, catalog):
    department = Department.objects.create(code="EXP-BROWSER",name="经营费用验收部")
    credentials = {}
    for key, actions in (("entry","view create revise"),("review","view confirm")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        create_operator(admin=admin,catalog=catalog,username="manual_exp_"+key,password=password,
            department=department,department_ids=(department.pk,),
            rights={RESOURCE:actions, "hr.department":"view"},menus=(RESOURCE,"hr.department"))
        credentials["MBOSS_E2E_MANUAL_EXP_"+key.upper()] = password
    return credentials
