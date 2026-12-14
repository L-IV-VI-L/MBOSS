"""超级控制面的只读查询，不把授权编辑能力转成普通管理员的目录读取权。"""

from django.db.models import Case, Q, Value, When

from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.rbac.models import Module, Permission, Role, RoleDelegation
from apps.rbac.services.policy import DepartmentTree, PolicyDenied
from apps.rbac.services.workbench import ROLE_CODE
from apps.rbac.services.job_roles import JOBS


def roles(*, actor):
    """读取当前超级身份后返回稳定排序的角色；分页和显式字段输出由 API 完成。"""
    current_superuser(actor)
    return Role.objects.order_by("pk")


def role(*, actor, role_id):
    """控制面不存在的目标也使用统一拒绝，不能通过错误正文探测目标。"""
    result = roles(actor=actor).filter(pk=role_id).first()
    if result is None:
        raise PolicyDenied()
    return result


def authorizations(*, actor, role_id):
    """返回一个角色完整配置，不返回声明回调、SQL、密码或业务数据。"""
    target = role(actor=actor, role_id=role_id)
    grants = target.grants.select_related("permission").prefetch_related("departments", "fields__permission").order_by("pk")
    return {
        "menus": list(target.rolemenu_set.order_by("permission__code").values_list("permission__code", flat=True)),
        "grants": [
            {"action": grant.permission.code, "scope": grant.scope,
             "departments": sorted(item.department_id for item in grant.departments.all()),
             "fields": [{"code": item.permission.code, "read_state": item.read_state, "can_write": item.can_write}
                        for item in sorted(grant.fields.all(), key=lambda item: item.permission.code)]}
            for grant in grants
        ],
    }


def members(*, actor, role_id):
    """成员清单只对超级控制面开放，普通成员写入不隐含账号读取权。"""
    target = role(actor=actor, role_id=role_id)
    return User.objects.filter(roles=target).order_by("pk")


def member_candidates(*, actor, role_id, query):
    """先排除现有成员和停用账号，再按登录名或姓名查找可选人。"""
    target = role(actor=actor, role_id=role_id)
    rows = User.objects.filter(is_active=True).exclude(roles=target)
    if not target.is_active or target.code == ROLE_CODE:
        return rows.none()
    if target.is_builtin:
        rows = rows.filter(department_id__in=DepartmentTree().valid)
    if query:
        return rows.filter(Q(username__icontains=query) | Q(display_name__icontains=query)).order_by(
            Case(When(username=query, then=Value(0)), default=Value(1)), "pk")
    return rows.order_by("pk")


def account_roles(*, actor, user_id):
    """为超级控制面的单账号授权页列出角色及其实际覆盖模块。"""
    current_superuser(actor)
    target = User.objects.select_related("department").filter(pk=user_id).first()
    if target is None:
        raise PolicyDenied()
    assigned = set(target.roles.values_list("pk", flat=True))
    role_modules = {}
    for relation in ("grants", "rolemenu"):
        pairs = Role.objects.filter(**{relation + "__isnull": False}).values_list(
            "pk", relation + "__permission__resource__module__code").distinct()
        for role_id, module_code in pairs:
            role_modules.setdefault(role_id, set()).add(module_code)
    rows = []
    manual_ids = []
    presets = {job.code: job for job in JOBS}
    for role in Role.objects.order_by("id").values("id", "code", "name", "is_active", "is_protected", "is_builtin"):
        pk = role["id"]
        managed = role["code"] == ROLE_CODE
        preset = presets.get(role["code"]) if role["is_builtin"] else None
        if preset:
            role.update(preset="system" if preset.system else "special" if preset.special else "job",
                        description=preset.description)
            if preset.system:
                # 只读依赖也会出现在实际授权模块中，分配页按主系统归类。
                role["primary_module"] = preset.system
        if pk in assigned and not managed:
            manual_ids.append(pk)
        rows.append({**role, "assigned": pk in assigned, "managed": managed, "modules": sorted(role_modules.get(pk, ()))})
    return {"roles": rows, "role_ids": manual_ids, "department_id": target.department_id,
            "department_name": target.department.name if target.department_id in DepartmentTree().valid else None}


def delegations(*, actor, role_id):
    """超级身份可查看指定管理角色的委派配置，包括停用角色以便回收。"""
    target = role(actor=actor, role_id=role_id)
    return RoleDelegation.objects.filter(manager_role=target).order_by("pk")


def modules(*, actor):
    """控制面列出已发布模块及开关，不暴露内部串行锁模块。"""
    from apps.rbac.services.control import CONTROL_MODULE
    current_superuser(actor)
    return Module.objects.exclude(code=CONTROL_MODULE).order_by("code")


def permissions(*, actor):
    """只读已发布的权限目录；关闭模块的配置仍可由超级控制面维护。"""
    current_superuser(actor)
    return Permission.objects.select_related("resource__module").order_by("code")
