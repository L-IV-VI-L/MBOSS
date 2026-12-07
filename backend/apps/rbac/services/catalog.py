"""受控发布权限目录、保留已有授权；不创建角色、不开放业务 API。"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, OperationalError, transaction

from apps.core.models import User
from apps.core.services.guards import current_superuser
from apps.infra.services import control_audit
from apps.rbac.models import Module, Permission, Resource
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import (
    CONTROL_MODULE, Catalog, CatalogConflict, CatalogError, build_catalog,
)


@dataclass(frozen=True, slots=True)
class SyncResult:
    """本次声明目录的新增、更新和未变行数，不含控制锁及审计行。"""

    created: int
    updated: int
    unchanged: int


def _compatible_definition(previous, current):
    """仅允许增补字段、动作和范围；既有语义变化要求单独迁移与回退方案。"""
    if not isinstance(previous, dict) or set(previous) != set(current):
        return False
    if previous["contract_version"] != current["contract_version"] or previous["ownership_key"] != current["ownership_key"]:
        return False
    if not isinstance(previous["scopes"], list) or any(scope not in current["scopes"] for scope in previous["scopes"]):
        return False
    for key in ("actions", "fields"):
        if not isinstance(previous[key], dict):
            return False
        if any(name not in current[key] or value != current[key][name] for name, value in previous[key].items()):
            return False
    return True


def _save_changed(instance, values, counts):
    """显式 full_clean，仅在值变化时写入，保证重复同步不刷新业务更新时间。"""
    created = instance.pk is None
    changed = created or any(getattr(instance, key) != value for key, value in values.items())
    if not changed:
        counts[2] += 1
        return instance
    for key, value in values.items():
        setattr(instance, key, value)
    instance.full_clean()
    instance.save()
    counts[0 if created else 1] += 1
    return instance


def _permission_values(catalog):
    """展开声明；公开只读及内部字段不生成 FIELD，所有可写字段都有目录。"""
    values = {}
    for code, spec in catalog.resources.items():
        for action in spec.actions:
            values[f"{code}.action.{action.key}"] = {
                "resource_code": code, "kind": Permission.Kind.ACTION, "key": action.key,
                "name": action.name, "is_sensitive": action.is_sensitive,
                "parent_code": None, "path": "", "sort_order": 0,
            }
        for field in spec.fields:
            if field.needs_permission:
                values[f"{code}.field.{field.key}"] = {
                    "resource_code": code, "kind": Permission.Kind.FIELD, "key": field.key,
                    "name": field.name, "is_sensitive": field.is_sensitive,
                    "parent_code": None, "path": "", "sort_order": 0,
                }
        for menu in spec.menus:
            values[f"{code}.menu.{menu.key}"] = {
                "resource_code": code, "kind": Permission.Kind.MENU, "key": menu.key,
                "name": menu.name, "is_sensitive": False,
                "parent_code": menu.parent, "path": menu.path, "sort_order": menu.sort_order,
            }
    return values


def _sync_once(catalog, *, publish_workbench, enable_workbench):
    """完整事务发布：先锁控制行，再读旧状态、核对、更新及写成功审计。

    输入已校验的 Catalog，返回 SyncResult。兼容性、模型或数据库异常
    将整个事务回滚；禁止在外层业务原子事务内调用。
    """
    with transaction.atomic(durable=True):
        # 只允许此维护入口初始化载体，唯一编码处理首次并发创建；异常时整个事务回滚。
        control, created = Module.objects.get_or_create(
            code=CONTROL_MODULE, defaults={"name": "平台控制锁", "enabled": False},
        )
        if created:
            control.full_clean()
        with control_transaction():
            old_modules = {item.code: item for item in Module.objects.exclude(code=CONTROL_MODULE)}
            old_resources = {item.code: item for item in Resource.objects.select_related("module")}
            old_permissions = {item.code: item for item in Permission.objects.select_related("resource")}
            permissions = _permission_values(catalog)
            if set(old_modules) - set(catalog.modules) or set(old_resources) - set(catalog.resources) or set(old_permissions) - set(permissions):
                raise CatalogConflict("声明遗漏已发布目录；需显式迁移，不能静默删除或复用编码。")
            for code, old in old_resources.items():
                if old.module.code != code.split(".")[0]:
                    raise CatalogConflict("已有资源的模块归属与编码不一致。")
                if not old.definition and old.permissions.exists():
                    raise CatalogConflict("已有资源缺少发布摘要，需显式核对后迁移。")
                if old.definition and not _compatible_definition(old.definition, catalog.resources[code].definition()):
                    raise CatalogConflict("资源归属、范围、动作或字段语义已变化，普通同步拒绝覆盖。")
            for code, old in old_permissions.items():
                proposed = permissions[code]
                if (old.resource.code, old.kind, old.key, old.is_sensitive) != (
                    proposed["resource_code"], proposed["kind"], proposed["key"], proposed["is_sensitive"],
                ):
                    raise CatalogConflict("已发布权限的类型、归属或敏感标记不能通过同步改变。")
            counts, modules, resources, saved = [0, 0, 0], {}, {}, {}
            for code, spec in catalog.modules.items():
                modules[code] = _save_changed(old_modules.get(code, Module(code=code)), {
                    "name": spec.name, "version": spec.version, "sort_order": spec.sort_order,
                }, counts)
            for code, spec in catalog.resources.items():
                resources[code] = _save_changed(old_resources.get(code, Resource(code=code)), {
                    "module": modules[code.split(".")[0]], "name": spec.name, "definition": spec.definition(),
                }, counts)
            # 按上级优先保存菜单；整个声明已检查成环，不需临时清空旧树或跨事务补父级。
            pending = dict(permissions)
            while pending:
                for code, values in list(pending.items()):
                    parent_code = values["parent_code"]
                    if parent_code is not None and parent_code not in saved:
                        continue
                    saved[code] = _save_changed(old_permissions.get(code, Permission(code=code)), {
                        "resource": resources[values["resource_code"]],
                        "kind": values["kind"], "key": values["key"], "name": values["name"],
                        "is_sensitive": values["is_sensitive"], "parent": saved.get(parent_code),
                        "path": values["path"], "sort_order": values["sort_order"],
                    }, counts)
                    del pending[code]
            # 全权角色已发布后，受控目录升级同步刷新其授权，业务停用开关保持显式管理。
            from apps.rbac.services.workbench import reconcile_workbench
            reconcile_workbench(catalog, publish=publish_workbench, enable=enable_workbench)
            result = SyncResult(*counts)
            control_audit.record_catalog_sync(created=result.created, updated=result.updated, unchanged=result.unchanged)
            return result


def synchronize_catalog(catalog, *, publish_workbench=False, enable_workbench=False):
    """供可信维护命令发布完整目录；不能接收业务请求构造的声明。

    这是独立提交入口，不允许包在外层业务事务里。数据库死锁/锁超时最多
    重试整个事务三次；其他错误整体回滚并独立记录安全失败分类。
    返回 SyncResult；声明错误抛出 CatalogError，模型/数据库异常原样抛出，
    外层业务事务调用由 durable 原子事务抛出 RuntimeError。
    """
    try:
        if type(catalog) is not Catalog:
            raise CatalogError("同步入口必须接收已校验的 Catalog。")
        catalog = build_catalog(tuple(catalog.modules.values()))
        for attempt in range(3):
            try:
                return _sync_once(catalog, publish_workbench=publish_workbench, enable_workbench=enable_workbench)
            except OperationalError as error:
                if not error.args or error.args[0] not in {1205, 1213} or attempt == 2:
                    raise
    except (CatalogError, ValidationError, DatabaseError) as error:
        reason = "conflict" if isinstance(error, CatalogConflict) else "database" if isinstance(error, DatabaseError) else "invalid"
        control_audit.record_control_failure("catalog.sync", reason)
        raise


def set_module_enabled(code, enabled, *, actor, catalog):
    """受保护控制面修改开关；actor 必须来自可信认证链，客户端 id 不能直接使用。

    锁内重取有效超级账号，不能相信传入对象的缓存标记。此服务不是登录或
    业务授权；HTTP 入口仅由超级控制面调用，普通角色不能修改模块开关。
    code 来自注册目录，enabled 为 bool，返回更新后的 Module；身份不符合
    时抛出 PermissionDenied，非法目录参数抛出 CatalogError，数据库错误回滚。
    """
    current_actor = None
    # 仅在校验通过后才把目标编码放进审计，避免把任意调用参数保存为详情。
    audit_target = code if type(catalog) is Catalog and isinstance(code, str) and code in catalog.modules else ""
    try:
        if type(catalog) is not Catalog or not isinstance(code, str) or type(enabled) is not bool or code not in catalog.modules or code == CONTROL_MODULE:
            raise CatalogError("模块或启停参数不合法。")
        with transaction.atomic(durable=True), control_transaction():
            actor_id = actor.pk if isinstance(actor, User) and type(actor.pk) is int else None
            current_actor = User.objects.filter(pk=actor_id).first()
            current_superuser(actor)
            module = Module.objects.get(code=code)
            before = module.enabled
            if before != enabled:
                module.enabled = enabled
                module.full_clean()
                module.save(update_fields=["enabled", "updated_at"])
            control_audit.record_module_state(actor=current_actor, module=module, before=before, after=enabled)
            return module
    except (CatalogError, PermissionDenied, DatabaseError, Module.DoesNotExist) as error:
        reason = "denied" if isinstance(error, PermissionDenied) else "database" if isinstance(error, DatabaseError) else "invalid"
        control_audit.record_control_failure("module.set_enabled", reason, actor=current_actor, target_id=audit_target)
        raise


def published_spec(resource, catalog):
    """对同一次查询读出的资源、模块和声明做一致性校验。"""
    spec = catalog.resources.get(resource.code)
    if (spec is None or not resource.module.enabled or resource.module.code != resource.code.split(".")[0]
            or resource.definition != spec.definition()):
        raise PermissionDenied("资源未注册或尚不可用。")
    return spec


def require_enabled_resource(code, *, catalog):
    """按完整资源 code 和可信 Catalog 返回已发布 ResourceSpec。

    逐次查询当前开关及摘要；未知、错归属、停用或未同步时 PermissionDenied。
    返回声明不意味着获得任何业务授权，调用方仍须执行统一策略链。
    """
    if type(catalog) is not Catalog or not isinstance(code, str):
        raise PermissionDenied("资源未注册或尚不可用。")
    if code not in catalog.resources:
        raise PermissionDenied("资源未注册或尚不可用。")
    resource = Resource.objects.select_related("module").filter(code=code).first()
    if resource is None:
        raise PermissionDenied("资源未注册或尚不可用。")
    return published_spec(resource, catalog)
