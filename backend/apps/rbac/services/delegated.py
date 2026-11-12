"""受限委派的读取服务；独立 view 授权、显式委派及保护过滤先于分页和投影。"""

from django.db.models import Q

from apps.rbac.models import Role, RoleDelegation
from apps.rbac.services.policy import PolicyDenied, for_user


def _targets(context, *, assign=False):
    """委派来自当前有效管理角色；关闭和撤回不使用跨请求缓存。"""
    filters = {"can_assign": True} if assign else {}
    return RoleDelegation.objects.filter(
        Q(can_assign=True) | Q(can_edit=True),
        manager_role__users=context.current_user(), manager_role__is_active=True, **filters,
    ).values("target_role_id")


def roles(*, actor):
    """角色 ALL 读取权仍与委派目标取交集；返回查询以便过滤后分页。"""
    context = for_user(actor)
    context.require_action("rbac.role", "view")
    rows = Role.objects.filter(is_protected=False, is_builtin=False, pk__in=_targets(context))
    return context.scope("rbac.role", "view").filter(rows)


def role(*, actor, role_id):
    """无权与不存在目标统一拒绝，输出前重新确认当前委派。"""
    target = roles(actor=actor).filter(pk=role_id).first()
    if target is None:
        raise PolicyDenied()
    return target


def _member_role(context, target):
    """成员读取需独立 member view 与成员委派；元信息委派不提供人员清单。"""
    context.require_action("rbac.member", "view")
    if not _targets(context, assign=True).filter(target_role_id=target.pk).exists():
        raise PolicyDenied()


def role_data(*, actor, role_id):
    """字段由 view 投影，写入能力仅作交互提示；隐藏元信息不回填默认值。"""
    context = for_user(actor)
    target = role(actor=actor, role_id=role_id)
    data = context.project("rbac.role", "view", target, {
        key: getattr(target, key) for key in ("id", "name", "description", "is_active")
    })
    editable = []
    for key in ("name", "description", "is_active"):
        try:
            context.require_delegation(target, "edit", fields={key})
            editable.append(key)
        except PolicyDenied:
            pass
    try:
        _member_role(context, target)
        can_view_members = True
    except PolicyDenied:
        can_view_members = False
    try:
        context.require_delegation(target, "assign")
        can_assign = True
    except PolicyDenied:
        can_assign = False
    return {**data, "editable_fields": editable, "can_assign": can_assign, "can_view_members": can_view_members}


def members(*, actor, role_id, candidates=False):
    """成员范围与保护过滤均在 count/分页之前；候选额外排除无效和已加入账号。"""
    context = for_user(actor)
    target = role(actor=actor, role_id=role_id)
    _member_role(context, target)
    rows = context.scope("rbac.member", "view").filter(context.assignable_users())
    if candidates:
        return rows.filter(is_active=True).exclude(roles=target) if target.is_active else rows.none()
    return rows.filter(roles=target)


def member_data(*, actor, role_id, user):
    """逐账号投影只使用覆盖该账号的 view Grant，不展开部门及其他角色。"""
    context = for_user(actor)
    _member_role(context, role(actor=actor, role_id=role_id))
    if not context.assignable_users().filter(pk=user.pk).exists():
        raise PolicyDenied()
    return context.project("rbac.member", "view", user, {
        key: getattr(user, key) for key in ("id", "username", "display_name", "is_active")
    })
