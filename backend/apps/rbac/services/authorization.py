"""角色、授权与受限委派的唯一写入口；所有变更复用控制锁和安全审计。"""

from contextlib import contextmanager
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.infra.services.authorization_audit import record_change, record_denial
from apps.infra.models import AuditLog
from apps.rbac.models import Grant, GrantDepartment, GrantField, Permission, Role, RoleDelegation, RoleMenu, UserRole
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.policy import DepartmentTree, PolicyDenied, for_user
from apps.rbac.services.workbench import ROLE_CODE
from apps.rbac.services.job_roles import JOB_CODES


@dataclass(frozen=True, slots=True)
class FieldRule:
    """一份 Grant 的字段配置；缺省隐藏且不可写。"""

    code: str
    read_state: str = "HIDDEN"
    can_write: bool = False


@dataclass(frozen=True, slots=True)
class GrantRule:
    """动作和范围绑定，指定部门及字段不在角色全局合并。"""

    action: str
    scope: str
    departments: tuple[int, ...] = ()
    fields: tuple[FieldRule, ...] = ()


@contextmanager
def _change(actor, *, catalog, superuser=False):
    """事务内先取得统一锁并核验身份，外层回滚后再保存安全失败事件。"""
    try:
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(actor, catalog=catalog)
            if superuser:
                current_superuser(actor)
            yield context
    except (PermissionDenied, ValidationError, DatabaseError, CatalogError) as error:
        record_denial(actor=actor, reason="database" if isinstance(error, DatabaseError) else "denied")
        raise


def _role(role_id, *, members=False):
    """只按内部正整数定位目标，未知目标不暴露存在性差异。"""
    if type(role_id) is not int or role_id <= 0:
        raise PolicyDenied("delegation")
    role = Role.objects.filter(pk=role_id).first()
    # 岗位预设只开放成员维护。工作台全权角色连成员也只能由系统维护。
    if role is None or role.code == ROLE_CODE or (role.is_builtin and not members):
        raise PolicyDenied("delegation")
    return role


def create_role(*, actor, catalog, code, name, protected=True, description=""):
    """超级控制面创建空角色，不复制角色、不默认赋权。"""
    with _change(actor, catalog=catalog, superuser=True) as context:
        if (type(protected) is not bool or not isinstance(code, str) or not isinstance(name, str)
                or code.strip().casefold() in JOB_CODES | {ROLE_CODE}):
            raise PolicyDenied("delegation")
        if Role.objects.filter(is_builtin=True, name=name.strip()).exists():
            raise ValidationError("请勿使用已安装的内置角色名称。")
        role = Role(code=code, name=name, is_protected=protected, description=description)
        role.full_clean()
        role.save()
        record_change(actor=context.current_user(), action="role.create", target=role)
        return role


def update_role(*, actor, catalog, role_id, changes):
    """普通管理员只在动作、字段及显式委派内维护普通元信息，不可编辑保护字段。"""
    with _change(actor, catalog=catalog) as context:
        if not isinstance(changes, dict) or not changes or set(changes) - {"name", "description", "is_active"}:
            raise PolicyDenied("delegation")
        if "is_active" in changes and type(changes["is_active"]) is not bool:
            raise PolicyDenied("delegation")
        role = _role(role_id)
        context.require_delegation(role, "edit", fields=set(changes))
        if "name" in changes and changes["name"] != role.name:
            if not isinstance(changes["name"], str) or Role.objects.filter(is_builtin=True, name=changes["name"].strip()).exists():
                raise ValidationError("请填写有效名称，勿使用已安装的内置角色名称。")
        for field, value in changes.items():
            setattr(role, field, value)
        role.full_clean()
        role.save()
        record_change(actor=context.current_user(), action="role.update", target=role)
        return role


def set_role_protection(*, actor, catalog, role_id, protected):
    """保护标记只允许超级控制面修改，模型反查敏感能力和已有委派。"""
    with _change(actor, catalog=catalog, superuser=True) as context:
        if type(protected) is not bool:
            raise PolicyDenied("delegation")
        role = _role(role_id)
        role.is_protected = protected
        role.full_clean()
        role.save()
        record_change(actor=context.current_user(), action="role.update", target=role)
        return role


def _published_permission(code, kind, catalog):
    """配置关闭模块的权限也可以，但必须是当前声明已发布的正确目录。"""
    permission = Permission.objects.select_related("resource").filter(code=code, kind=kind).first()
    if permission is None:
        raise PolicyDenied("context")
    resource = permission.resource
    spec = catalog.resources.get(resource.code)
    if spec is None or resource.definition != spec.definition():
        raise PolicyDenied("context")
    entries = spec.actions if kind == "ACTION" else spec.menus if kind == "MENU" else tuple(field for field in spec.fields if field.needs_permission)
    declared = next((entry for entry in entries if entry.key == permission.key), None)
    if declared is None or code != f"{resource.code}.{kind.lower()}.{permission.key}":
        raise PolicyDenied("context")
    if kind != "MENU" and permission.is_sensitive != declared.is_sensitive:
        raise PolicyDenied("context")
    return permission, spec, declared


def replace_authorizations(*, actor, catalog, role_id, grants, menus=()):
    """完整替换一个角色的授权；全部验证后同事务发布，不接受跨资源字段拼接。

    grants 为 GrantRule tuple，menus 为完整 MENU 编码 tuple；新字段缺省隐藏。
    返回角色；任一非法范围、敏感能力、字段或审计错误回滚全部替换。
    """
    with _change(actor, catalog=catalog, superuser=True) as context:
        role = _role(role_id)
        if not isinstance(grants, tuple) or not isinstance(menus, tuple) or any(type(rule) is not GrantRule for rule in grants):
            raise PolicyDenied("context")
        identities, prepared, tree = set(), [], DepartmentTree()
        for rule in grants:
            permission, spec, action = _published_permission(rule.action, "ACTION", catalog)
            identity = (permission.pk, rule.scope)
            if identity in identities or rule.scope not in spec.scopes_for(action.key):
                raise PolicyDenied("context")
            identities.add(identity)
            if not isinstance(rule.departments, tuple) or len(set(rule.departments)) != len(rule.departments):
                raise PolicyDenied("context")
            if rule.scope != "CUSTOM" and rule.departments:
                raise PolicyDenied("context")
            if any(type(pk) is not int or pk not in tree.valid for pk in rule.departments):
                raise PolicyDenied("context")
            grant = Grant(role=role, permission=permission, scope=rule.scope)
            # 旧关系稍后统一替换，不让唯一性检查把待替换的自身视为冲突。
            grant.full_clean(validate_constraints=False)
            if not isinstance(rule.fields, tuple) or any(type(field) is not FieldRule for field in rule.fields):
                raise PolicyDenied("context")
            fields, seen = [], set()
            for field in rule.fields:
                field_permission, field_spec, declared = _published_permission(field.code, "FIELD", catalog)
                if field.code in seen or field_permission.resource_id != permission.resource_id:
                    raise PolicyDenied("field")
                seen.add(field.code)
                if type(field.can_write) is not bool or field.read_state not in GrantField.ReadState.values:
                    raise PolicyDenied("field")
                if field.can_write and (not declared.writable or not action.allows_write):
                    raise PolicyDenied("field")
                if not role.is_protected and declared.is_sensitive and (field.read_state == "PLAIN" or field.can_write):
                    raise PolicyDenied("field")
                fields.append((field_permission, field))
            prepared.append((grant, rule.departments, fields))
        if any(not isinstance(code, str) for code in menus) or len(set(menus)) != len(menus):
            raise PolicyDenied("context")
        menu_permissions = [_published_permission(code, "MENU", catalog)[0] for code in menus]
        Grant.objects.filter(role=role).delete()
        RoleMenu.objects.filter(role=role).delete()
        for grant, departments, fields in prepared:
            grant.full_clean()
            grant.save()
            for department_id in departments:
                detail = GrantDepartment(grant=grant, department_id=department_id)
                detail.full_clean()
                detail.save()
            for permission, rule in fields:
                policy = GrantField(grant=grant, permission=permission, read_state=rule.read_state, can_write=rule.can_write)
                policy.full_clean()
                policy.save()
        for permission in menu_permissions:
            menu = RoleMenu(role=role, permission=permission)
            menu.full_clean()
            menu.save()
        record_change(actor=context.current_user(), action="role.authorize", target=role, count=len(grants))
        return role


def set_delegation(*, actor, catalog, manager_role_id, target_role_id, can_assign, can_edit):
    """委派关系只由超级控制面维护；全 false 明确回收，不改变任何授权内容。"""
    with _change(actor, catalog=catalog, superuser=True) as context:
        if type(can_assign) is not bool or type(can_edit) is not bool:
            raise PolicyDenied("delegation")
        manager, target = _role(manager_role_id), _role(target_role_id)
        existing = RoleDelegation.objects.filter(manager_role=manager, target_role=target).first()
        if not can_assign and not can_edit:
            if existing:
                existing.delete()
        else:
            delegation = existing or RoleDelegation(manager_role=manager, target_role=target)
            delegation.can_assign, delegation.can_edit = can_assign, can_edit
            delegation.full_clean()
            delegation.save()
        record_change(actor=context.current_user(), action="role.delegate", target=target)


def assign_role(*, actor, catalog, role_id, user_id, remove=False):
    """成员增删要求管理动作和委派；禁止普通管理员自授或修改受保护成员。"""
    with _change(actor, catalog=catalog) as context:
        if type(user_id) is not int or type(remove) is not bool:
            raise PolicyDenied("delegation")
        role = _role(role_id, members=True)
        target = User.objects.filter(pk=user_id).first()
        if target is None or (not remove and (not role.is_active or not target.is_active)):
            raise PolicyDenied("delegation")
        context.require_delegation(role, "assign", target_user=target)
        if not remove and role.is_builtin and target.department_id not in DepartmentTree().valid:
            raise ValidationError("分配岗位前请先设置账号权限部门，确保部门和上级均有效。")
        if remove:
            UserRole.objects.filter(role=role, user=target).delete()
        else:
            membership = UserRole(role=role, user=target)
            if not UserRole.objects.filter(role=role, user=target).exists():
                membership.full_clean()
                membership.save()
        # 角色变化实时解析，不把角色快照加入 Session，也不冒充凭证变更。
        record_change(actor=context.current_user(), action="role.assign", target=target)


def change_role_members(*, actor, catalog, role_id, user_ids, operation):
    """一次加减同一角色。先复核全部账号，成员、其他角色与审计在同一控制事务内处理。"""
    with _change(actor, catalog=catalog) as context:
        if operation not in ("add", "remove") or not isinstance(user_ids, list) or not 1 <= len(user_ids) <= 100:
            raise ValidationError("请选择 1 到 100 个账号及成员操作。")
        if any(type(pk) is not int or pk < 1 for pk in user_ids) or len(set(user_ids)) != len(user_ids):
            raise ValidationError("账号清单无效。")
        role = _role(role_id, members=True)
        context.require_delegation(role, "assign")
        operator = context.current_user()
        targets = User.objects.all()
        if not operator.is_superuser:
            # 批量选择来自受限角色的可见成员；提交时重新执行同一读取范围和保护过滤。
            context.require_object("rbac.role", "view", role)
            targets = context.scope("rbac.member", "view").filter(context.assignable_users())
        adding = operation == "add"
        if adding:
            if not role.is_active:
                raise PolicyDenied("delegation")
            targets = targets.filter(is_active=True)
            if role.is_builtin:
                targets = targets.filter(department_id__in=DepartmentTree().valid)
        if targets.filter(pk__in=user_ids).values("pk").distinct().count() != len(user_ids):
            raise PolicyDenied("delegation")
        memberships = UserRole.objects.filter(role=role, user_id__in=user_ids)
        existing = set(memberships.values_list("user_id", flat=True))
        changed = sorted(set(user_ids) - existing if adding else existing)
        if adding:
            UserRole.objects.bulk_create([UserRole(role=role, user_id=pk) for pk in changed])
        elif changed:
            memberships.delete()
        AuditLog.objects.bulk_create([
            AuditLog(actor=operator, actor_label=operator.audit_label, action="role.assign", target_id=str(pk),
                     detail={"added" if adding else "removed": [role.pk]})
            for pk in changed
        ])
        return len(changed)


_UNSET = object()


def replace_account_roles(*, actor, catalog, user_id, role_ids, expected_role_ids, expected_department_id=_UNSET):
    """锁内用原配置比对并替换人工角色，保护系统绑定和并行管理操作。"""
    with _change(actor, catalog=catalog, superuser=True) as context:
        target = User.objects.filter(pk=user_id).first()
        if target is None:
            raise PolicyDenied("delegation")
        # 新版分配页还要核对打开时的权限部门，防止调岗后按另一范围意外授权。
        if expected_department_id is not _UNSET and expected_department_id != target.department_id:
            raise ValidationError("账号所属部门已变更，请重新读取角色后核对。")
        for values in (role_ids, expected_role_ids):
            if not isinstance(values, list) or any(type(pk) is not int or pk < 1 for pk in values) or len(set(values)) != len(values):
                raise ValidationError("角色清单无效。")
        existing = UserRole.objects.filter(user=target).exclude(role__code=ROLE_CODE)
        current = set(existing.values_list("role_id", flat=True))
        if current != set(expected_role_ids):
            raise ValidationError("账号角色已变更，请刷新后核对。")
        desired = set(role_ids)
        added, removed = desired - current, current - desired
        candidates = Role.objects.filter(pk__in=added, is_active=True).exclude(code=ROLE_CODE)
        if candidates.filter(is_builtin=True).exists() and target.department_id not in DepartmentTree().valid:
            raise ValidationError("分配岗位前请先设置账号权限部门，确保部门和上级均有效。")
        allowed = candidates.count()
        if allowed != len(added) or (added and not target.is_active):
            raise ValidationError("请选择可分配的有效角色和账号。")
        existing.filter(role_id__in=removed).delete()
        UserRole.objects.bulk_create([UserRole(user=target, role_id=pk) for pk in sorted(added)])
        operator = context.current_user()
        AuditLog.objects.create(actor=operator, actor_label=operator.audit_label,
                                action="role.assign", target_id=str(target.pk),
                                detail={"added": sorted(added), "removed": sorted(removed)})
