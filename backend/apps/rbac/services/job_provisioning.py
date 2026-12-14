"""只新增经过审阅的内置岗位。目录、账号、部门、现有授权和业务表均不由本入口维护。"""

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Trim

from apps.infra.models import AuditLog
from apps.rbac.models import Grant, GrantField, Permission, Role, RoleMenu
from .control import control_transaction
from .declarations import CatalogConflict
from .job_roles import CONTROL_ACTIONS, FIELDS, JOBS, SYSTEM_JOBS
from .registry import get_catalog


def _definition(job, catalog, permissions):
    """校验本版动作、字段和范围，再将稳定编码解析到目标库的目录主键。"""
    menus, grants = set(), {}

    def lookup(resource, kind, entry):
        code = f"{resource}.{kind.lower()}.{entry.key}"
        obj = permissions.get(code)
        if (not obj or obj.resource.code != resource or obj.resource.module.code != resource.partition(".")[0]
                or obj.kind != kind or obj.key != entry.key
                or obj.is_sensitive != getattr(entry, "is_sensitive", False)
                or obj.resource.definition != definitions[resource]):
            raise CatalogConflict(f"权限目录未就绪，请先同步模块目录：{code}")
        return obj.pk

    definitions = {}
    if job.system:
        # 系统角色只在安装时展开。与已发布目录逐项核对，旧角色有任何差异均不自动重写。
        if job not in SYSTEM_JOBS or job.system not in {"hr", "pm", "finance"}:
            raise CatalogConflict("全功能角色必须来自受信任的业务系统清单。")
        for key, spec in catalog.resources.items():
            if key.partition(".")[0] != job.system:
                continue
            definitions[key] = spec.definition()
            menus.update(lookup(key, "MENU", menu) for menu in spec.menus)
            fields = {lookup(key, "FIELD", f): f for f in spec.fields if f.needs_permission}
            for action in spec.actions:
                if action.key in CONTROL_ACTIONS.get(key, ()):
                    continue
                if "ALL" not in spec.scopes_for(action.key):
                    raise CatalogConflict(f"系统业务动作不支持全公司范围：{key}.{action.key}")
                grants[lookup(key, "ACTION", action), "ALL"] = {
                    pk: ("PLAIN", field.writable and action.allows_write) for pk, field in fields.items()
                }
        if not menus or not grants:
            raise CatalogConflict(f"系统业务目录为空：{job.system}")
    for item in job.resources:
        key = item.resource
        spec = catalog.resources.get(key)
        if not spec or key in definitions or (not job.system and key not in FIELDS):
            raise CatalogConflict(f"岗位资源缺失或重复：{key}")
        definitions[key] = spec.definition()
        if job.system:
            # 例如财务报表要读取项目月结，但关联查询不能获得项目菜单或改写项目。
            if (key.partition(".")[0] not in {"hr", "pm", "finance"} or item.menu or item.actions
                    or item.write or item.scope != "ALL" or not item.read or "ALL" not in spec.scopes_for("view")):
                raise CatalogConflict(f"跨系统依赖只能按字段查看：{key}")
            action = next((a for a in spec.actions if a.key == "view"), None)
            fields = {f.key: f for f in spec.fields if f.needs_permission}
            read = set(item.read.split())
            if not action or not read <= fields.keys():
                raise CatalogConflict(f"关联查看字段已变更：{key}")
            grants[lookup(key, "ACTION", action), "ALL"] = {
                lookup(key, "FIELD", fields[field]): ("PLAIN", False) for field in sorted(read)
            }
            continue
        if item.menu:
            if len(spec.menus) != 1:
                raise CatalogConflict(f"请核对岗位菜单：{key}")
            menus.add(lookup(key, "MENU", spec.menus[0]))
        readonly, editable = FIELDS[key]
        read = set((item.read if item.read is not None else readonly + " " + editable).split())
        write = set((item.write if item.write is not None else editable).split())
        fields = {f.key: f for f in spec.fields if f.needs_permission}
        actions = {a.key: a for a in spec.actions}
        if (not (read | write) <= fields.keys() or not write <= set(editable.split())
                or any(not fields[name].writable for name in write)):
            raise CatalogConflict(f"岗位字段已变更：{key}")
        for name in ["view", *item.actions.split()]:
            action = actions.get(name)
            if (not action or item.scope not in spec.scopes_for(name) or item.scope not in {"SELF", "DEPT", "ALL"}
                    or (item.scope == "ALL" and (name != "view" or key not in {"pm.room", "pm.client", "hr.commission_scheme"}))):
                raise CatalogConflict(f"岗位动作或范围无效：{key}.{name}")
            identity = (lookup(key, "ACTION", action), item.scope)
            if identity in grants:
                raise CatalogConflict(f"岗位动作重复：{key}.{name}")
            # 读字段和写字段分别授权。确认等纯动作不附带对整张单据的写权。
            selected = read if name == "view" else write if action.allows_write else set()
            grants[identity] = {
                lookup(key, "FIELD", fields[field]): ("PLAIN", False) if name == "view" else ("HIDDEN", True)
                for field in sorted(selected)
            }
    return menus, grants


def _matches(role, job, menus, grants):
    """已有角色只作精确比对。成员分配与授权定义相互独立，成员变化不触发写入。"""
    if not (role.is_builtin and role.is_protected and role.is_active and role.code == job.code
            and role.name == job.name and role.description == job.description):
        return False
    if set(role.rolemenu_set.values_list("permission_id", flat=True)) != menus:
        return False
    existing = {}
    for row in role.grants.prefetch_related("fields", "departments"):
        if row.departments.all():
            return False
        existing[row.permission_id, row.scope] = {
            f.permission_id: (f.read_state, f.can_write) for f in row.fields.all()
        }
    return existing == grants


def _insert(job, menus, grants):
    """只写入全新、受保护的角色，按实际生成的主键关联菜单和字段。"""
    role = Role(code=job.code, name=job.name, description=job.description, is_protected=True, is_builtin=True)
    role.full_clean()
    role.save(force_insert=True)
    RoleMenu.objects.bulk_create([RoleMenu(role=role, permission_id=pk) for pk in sorted(menus)])
    Grant.objects.bulk_create([Grant(role=role, permission_id=pk, scope=scope) for pk, scope in grants])
    GrantField.objects.bulk_create([
        GrantField(grant=row, permission_id=pk, read_state=state, can_write=writable)
        for row in role.grants.all()
        for pk, (state, writable) in grants[row.permission_id, row.scope].items()
    ])
    AuditLog.objects.create(actor_label="management:sync_job_roles", action="role.create",
                            target_id=str(role.pk), detail={"code": job.code, "version": 1})


def sync_job_roles(*, apply=False):
    """预检与写入共用控制锁。任一身份冲突或授权漂移拒绝整批，绝不接管同名角色。"""
    catalog = get_catalog()
    with transaction.atomic(durable=True), control_transaction():
        # 只载入清单引用的资源。大段资源声明按资源预取一次，不在每个字段上重复传输。
        permissions = {p.code: p for p in Permission.objects.filter(
            resource__module__code__in={job.system for job in SYSTEM_JOBS}).prefetch_related("resource__module")}
        missing = []
        for job in JOBS:
            menus, grants = _definition(job, catalog, permissions)
            found = list(Role.objects.alias(clean_name=Trim("name")).filter(Q(code=job.code) | Q(clean_name=job.name)))
            if not found:
                missing.append((job, menus, grants))
            elif len(found) != 1 or not _matches(found[0], job, menus, grants):
                raise CatalogConflict(f"岗位 {job.name}（{job.code}）同名、同编码或配置不一致。请人工核对，未写入。")
        if apply:
            for job, menus, grants in missing:
                _insert(job, menus, grants)
        return tuple(job.code for job, _, _ in missing)
