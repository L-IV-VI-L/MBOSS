"""为普通 HR 建部门与管理员调层级准备独立组织树。"""
import secrets

from apps.core.models import User
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations


def seed_department_hierarchy(admin, catalog):
    root = Department.objects.create(code="HR05-ROOT", name="层级演练中心")
    branch = Department.objects.create(code="HR05-BRANCH", name="层级运营部", parent=root)
    Department.objects.create(code="HR05-EXISTING", name="原有业务组", parent=branch)
    password = secrets.token_urlsafe(24) + "Aa1!"
    user = User.objects.create_user("browser_hr05", password, department=root, must_change_password=False)
    role = create_role(actor=admin, catalog=catalog, code="hr05_browser", name="部门建档经办")
    view = tuple(FieldRule("hr.department.field." + key, "PLAIN") for key in ("code", "name", "parent_id", "is_active"))
    create = tuple(FieldRule("hr.department.field." + key, can_write=True) for key in ("code", "name", "parent_id"))
    replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=("hr.department.menu.manage",),
        grants=(GrantRule("hr.department.action.view", "DEPT_AND_CHILD", fields=view),
                GrantRule("hr.department.action.create", "DEPT_AND_CHILD", fields=create)))
    assign_role(actor=admin, catalog=catalog, role_id=role.pk, user_id=user.pk)
    return password
