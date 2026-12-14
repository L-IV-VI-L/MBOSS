"""联验数据仅在临时浏览器测试库使用，每位操作员只保留一个内置岗位。"""

import secrets

from apps.core.models import User
from apps.org.models import Department
from apps.pm.models import LiveRoom
from apps.rbac.models import Role
from apps.rbac.services.authorization import replace_account_roles
from apps.rbac.services.job_provisioning import sync_job_roles
from apps.rbac.services.job_roles import JOB_CODES


def use_job_roles(admin, catalog, environment):
    sync_job_roles(apply=True)
    environment["MBOSS_E2E_JOB_PRESETS"] = "1"
    # 交接演练的直播间已经被占用。开项联验使用未绑定的独立房间。
    LiveRoom.objects.create(room_code="JOB-NEW", name="岗位开项试播间")
    prefix = environment["MBOSS_DUTY_PREFIX"]
    accounts = {
        prefix + "_host": "job_host",
        prefix + "_first": "job_control",
        prefix + "_next": "job_control",
        prefix + "_sub": "job_control",
        prefix + "_review": "job_operations",
        prefix + "_manager": "job_manager",
        environment["MBOSS_E2E_SWAP_ENTRY"]: "job_operations",
        environment["MBOSS_E2E_SWAP_REVIEW"]: "job_manager",
        "browser_income_finance": "job_accounting",
        "browser_round_hr": "job_payroll",
        "browser_round_tax": "job_tax",
        environment["MBOSS_E2E_ROLE_PM"]: "job_manager",
        environment["MBOSS_E2E_ROLE_HR"]: "job_payroll",
        environment["MBOSS_E2E_ROLE_FINANCE"]: "job_accounting",
    }
    for code in ("job_hr", "job_cashier", "job_full_hr", "job_full_finance", "job_full_pm"):
        password = secrets.token_urlsafe(24)
        user = User.objects.create_user("browser_" + code, password, department=Department.objects.get(code="BROWSER-PAY"),
                                        must_change_password=False)
        accounts[user.username] = code
        environment["MBOSS_E2E_" + code.upper() + "_PASSWORD"] = password

    assert set(accounts.values()) == JOB_CODES
    for username, code in accounts.items():
        user = User.objects.get(username=username, is_superuser=False)
        role = Role.objects.get(code=code, is_builtin=True)
        replace_account_roles(actor=admin, catalog=catalog, user_id=user.pk, role_ids=[role.pk],
                              expected_role_ids=list(user.roles.values_list("pk", flat=True)))
        assert user.roles.get() == role
