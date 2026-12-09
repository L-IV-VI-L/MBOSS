"""在平台控制锁内维护统一工作台的系统角色、目录授权和超级身份成员。"""

from django.db import transaction

from apps.core.models import User
from apps.infra.models import AuditLog
from apps.rbac.models import Grant, GrantField, Module, Permission, Role, RoleMenu, UserRole
from apps.rbac.services.declarations import CatalogConflict


ROLE_CODE = "workbench_superuser"
BUSINESS_MODULES = frozenset({"hr", "pm", "finance"})


def _eligible_users():
    """排除停用或没有可用凭证的账号，强制改密由现有 Session 策略逐次执行。"""
    return {user.pk for user in User.objects.filter(is_active=True, is_superuser=True).only("id", "password")
            if user.has_usable_password()}


def sync_user_membership(user):
    """身份服务在自身持有控制锁的事务内调用，只增减自动角色。"""
    role = Role.objects.filter(code=ROLE_CODE, is_builtin=True, is_protected=True).first()
    if role is None:
        return
    if user.is_active and user.is_superuser and user.has_usable_password():
        UserRole.objects.get_or_create(user=user, role=role)
    else:
        UserRole.objects.filter(user=user, role=role).delete()


def reconcile_workbench(catalog, *, publish, enable):
    """目录发布事务内按可信声明维护授权；普通目录发布只刷新已经启用的系统角色。"""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("工作台角色必须随权限目录在同一事务发布。")
    role = Role.objects.filter(code=ROLE_CODE).first()
    if not publish and (role is None or not role.is_builtin):
        return
    if not BUSINESS_MODULES.issubset(catalog.modules) or "infra.audit" not in catalog.resources:
        raise CatalogConflict("统一工作台发布所需的模块声明尚未齐备。")
    if role is None:
        role = Role.objects.create(code=ROLE_CODE, name="超级管理员业务全权", is_builtin=True,
                                   is_protected=True, description="由工作台发布维护，按有效超级身份自动绑定。")
    elif not (role.is_active and role.is_builtin and role.is_protected):
        raise CatalogConflict("工作台专用角色编码已被占用或角色状态异常。")

    permissions = {p.code: p for p in Permission.objects.select_related("resource")}
    menus, grants = set(), set()
    for code, spec in catalog.resources.items():
        # 超级工作台只自动开通助手本人操作，不自动授予客服队列或跨账号会话权限。
        own_assistant = code in {"assistant.conversation", "assistant.feedback"}
        if not own_assistant and code.split(".")[0] not in BUSINESS_MODULES and code != "infra.audit":
            continue
        scope = Grant.Scope.SELF if own_assistant else Grant.Scope.ALL
        if scope not in spec.scopes:
            raise CatalogConflict("工作台角色要求资源显式支持指定授权范围。")
        for menu in spec.menus:
            menus.add(permissions[f"{code}.menu.{menu.key}"].pk)
        for action in spec.actions:
            if own_assistant and action.key not in {"view", "ask", "create"}:
                continue
            action_permission = permissions[f"{code}.action.{action.key}"]
            grant, _ = Grant.objects.get_or_create(role=role, permission=action_permission, scope=scope)
            grants.add(grant.pk)
            existing = {f.permission_id: f for f in grant.fields.all()}
            field_permissions = set()
            for field in spec.fields:
                if not field.needs_permission:
                    continue
                field_id = permissions[f"{code}.field.{field.key}"].pk
                field_permissions.add(field_id)
                writable = field.writable and action.allows_write
                policy = existing.get(field_id)
                if policy is None or policy.read_state != GrantField.ReadState.PLAIN or policy.can_write != writable:
                    GrantField.objects.update_or_create(grant=grant, permission_id=field_id,
                                                       defaults={"read_state": GrantField.ReadState.PLAIN, "can_write": writable})
            grant.fields.exclude(permission_id__in=field_permissions).delete()
    role.grants.exclude(pk__in=grants).delete()
    RoleMenu.objects.filter(role=role).exclude(permission_id__in=menus).delete()
    for permission_id in menus:
        RoleMenu.objects.get_or_create(role=role, permission_id=permission_id)
    expected = _eligible_users()
    members = UserRole.objects.filter(role=role)
    members.exclude(user_id__in=expected).delete()
    present = set(members.values_list("user_id", flat=True))
    UserRole.objects.bulk_create([UserRole(role=role, user_id=pk) for pk in sorted(expected - present)])
    if enable:
        enabled_codes = BUSINESS_MODULES | ({"infra", "assistant"} & catalog.modules.keys())
        for module in Module.objects.filter(code__in=enabled_codes, enabled=False):
            module.enabled = True
            module.save(update_fields=["enabled", "updated_at"])
            AuditLog.objects.create(actor_label="management:publish_workbench", action="module.set_enabled",
                                    target_id=module.code, detail={"before": False, "after": True})
    AuditLog.objects.create(actor_label="management:publish_workbench" if publish else "management:sync_modules",
                            action="workbench.publish", target_id=str(role.pk),
                            detail={"menus": len(menus), "actions": len(grants), "members": len(expected)})
