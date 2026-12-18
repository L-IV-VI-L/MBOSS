"""统一动作、记录范围与字段策略；业务模块只提供声明和可信归属适配器。"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Prefetch, Q, QuerySet, prefetch_related_objects

from apps.core.services.guards import current_identity
from apps.org.models import Department
from apps.rbac.models import Grant, GrantField, Permission, RoleMenu
from apps.rbac.services.catalog import published_spec, require_enabled_resource
from apps.rbac.services.declarations import Catalog, FieldClass, Ownership
from apps.rbac.services.job_roles import JOB_CODES
from apps.rbac.services.registry import get_catalog


class PolicyDenied(PermissionDenied):
    """对外统一拒绝，内部仅保留安全分类，不泄漏记录是否存在或字段值。"""

    def __init__(self, reason="scope"):
        self.reason = reason
        super().__init__("资源不可用或无访问权限。")


@dataclass(frozen=True, slots=True)
class Area:
    """一份 Grant 的范围，不携带其他动作或其他 Grant 的字段。"""

    all_records: bool = False
    departments: frozenset[int] = frozenset()
    owners: frozenset[int] = frozenset()

    def covers(self, ownership):
        return self.all_records or ownership.department_id in self.departments or ownership.owner_user_id in self.owners

    @property
    def empty(self):
        return not self.all_records and not self.departments and not self.owners


def _union(areas):
    """仅供同资源同动作内部合并；字段仍以逐记录合格 Grant 为准。"""
    areas = tuple(areas)
    return Area(
        any(area.all_records for area in areas),
        frozenset().union(*(area.departments for area in areas)),
        frozenset().union(*(area.owners for area in areas)),
    )


class DepartmentTree:
    """当前操作读取的部门图；无效上级链、断链及循环不提供范围。"""

    def __init__(self):
        self.nodes = {pk: (parent, active) for pk, parent, active in Department.objects.values_list("pk", "parent_id", "is_active")}
        self.valid = set()
        for pk in self.nodes:
            visited, node = set(), pk
            while node is not None:
                if node in visited or node not in self.nodes or not self.nodes[node][1]:
                    break
                visited.add(node)
                node = self.nodes[node][0]
            if node is None:
                self.valid.add(pk)

    def children(self, root):
        """只沿有效节点取后代，不能穿过停用节点扩大权限。"""
        if root not in self.valid:
            return frozenset()
        included, pending = set(), [root]
        while pending:
            node = pending.pop()
            if node in included:
                continue
            included.add(node)
            pending.extend(pk for pk, (parent, _) in self.nodes.items() if parent == node and pk in self.valid)
        return frozenset(included)


def _ownership(value):
    """缺映射保留 None；畸形类型不能以 True/字符串等方式匹配内部主键。"""
    if type(value) is not Ownership:
        raise PolicyDenied("context")
    if any(item is not None and (type(item) is not int or item <= 0) for item in (value.department_id, value.owner_user_id)):
        raise PolicyDenied("context")
    return value


def _scalar(value):
    """平面字段输出；子资源需独立授权，金额不经 float，复杂对象不自动展开。"""
    if value is None or type(value) in (str, bool, int):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise PolicyDenied("field")


@dataclass(frozen=True, slots=True)
class Resolved:
    """一次策略调用或同一只读页内的授权，不跨业务操作复用。"""

    user: object
    spec: object
    action: object
    grants: tuple


@dataclass(slots=True)
class _PageAccess:
    """仅在同一列表事务内复用授权来源，不保存人员、列表内容或行操作结果。"""

    user: object
    actions: dict = field(default_factory=dict)
    states: dict = field(default_factory=dict)


class ScopedAccess:
    """资源/动作绑定的范围句柄；每次使用重新解析有效授权。"""

    def __init__(self, context, resource, action):
        self.context, self.resource, self.action = context, resource, action

    def filter(self, queryset):
        """将未切片的对应模型 QuerySet 过滤为当前范围，返回稳定主键排序查询。

        无有效范围返回空结果；错模型/库、预分页或预聚合抛 PolicyDenied。
        部门/所有者 Q 只能来自已登记回调，用户条件在调用后经字段检查再应用。
        """
        resolved = self.context._resolve(self.resource, self.action)
        adapter = resolved.spec.adapter
        if (
            not isinstance(queryset, QuerySet) or adapter.query_model is None
            or queryset.model is not adapter.query_model or queryset.db != "default" or queryset.query.is_sliced
            or queryset._fields is not None or queryset.query.group_by or queryset.query.combinator
        ):
            raise PolicyDenied("context")
        area = _union(tuple(area for _, area in resolved.grants))
        condition = Q(pk__in=[])
        if area.all_records:
            condition = Q()
        else:
            try:
                conditions = [adapter.department_filter(area.departments)] if area.departments else []
                owner_filter = adapter.self_view_filter or adapter.owner_filter
                conditions.extend(owner_filter(owner) for owner in area.owners)
            except Exception as error:
                raise PolicyDenied("context") from error
            for part in conditions:
                if not isinstance(part, Q) or not part.children:
                    raise PolicyDenied("context")
                condition |= part
        # 移除未校验的排序和模型默认排序，模块如需排序须先检查 query_fields。
        return queryset.filter(condition).order_by("pk")

    def get(self, queryset, pk):
        """详情/写入均从范围内定位，猜测越权 id 与不存在 id 使用相同拒绝。"""
        if type(pk) is not int or pk <= 0:
            raise PolicyDenied()
        record = self.filter(queryset).filter(pk=pk).first()
        if record is None:
            raise PolicyDenied()
        self.context.require_object(self.resource, self.action, record)
        return record


class PolicyContext:
    """只由 for_user 构造的当前身份上下文，不接受客户端传入用户 id/角色。"""

    def __init__(self, actor, catalog):
        self._actor, self.catalog = actor, catalog
        self._page = None
        self.current_user()

    @contextmanager
    def list_projection(self):
        """供只读列表在一致性快照内使用。退出后原上下文和范围句柄立即恢复实时校验。"""
        if not connection.in_atomic_block or self._page is not None:
            raise PolicyDenied("context")
        self._page = _PageAccess(self.current_user())
        try:
            yield
        finally:
            self._page = None

    def current_user(self):
        """每次操作重读身份。列表的多行共享本次读取事务核实过的账号版本。"""
        if self._page is not None:
            return self._page.user
        try:
            user = current_identity(self._actor)
        except PermissionDenied as error:
            raise PolicyDenied("identity") from error
        if user.must_change_password:
            raise PolicyDenied("identity")
        return user

    def _resolve(self, resource, action):
        """同一页只按资源和动作复用授权来源，仍须对每条记录单独核验范围。"""
        if self._page is None:
            return self._resolve_current(resource, action)
        key = resource, action
        if key not in self._page.actions:
            self._page.actions[key] = self._resolve_current(resource, action)
        return self._page.actions[key]

    def _resolve_current(self, resource, action):
        """按完整资源 code 和动作 key 返回本次调用的 Resolved。

        实时解析角色、模块与有效部门；未知动作/不可用身份抛 PolicyDenied，
        无有效 Grant 保留空集合。超级标记不参与业务授权，数据库错误不降级。
        """
        user = self.current_user()
        try:
            spec = require_enabled_resource(resource, catalog=self.catalog)
        except PermissionDenied as error:
            raise PolicyDenied("module") from error
        action_spec = next((item for item in spec.actions if item.key == action), None)
        if action_spec is None:
            raise PolicyDenied("action")
        grants = list(Grant.objects.filter(
            role__users=user, role__is_active=True, permission__code=f"{resource}.action.{action}",
            permission__kind=Permission.Kind.ACTION, permission__resource__code=resource,
            permission__is_sensitive=action_spec.is_sensitive,
        ).select_related("role", "permission").prefetch_related(
            Prefetch("fields", queryset=GrantField.objects.select_related("permission"))))
        custom = [grant for grant in grants if grant.scope == Grant.Scope.CUSTOM]
        if custom:
            prefetch_related_objects(custom, "departments")
        # 内置岗位以有效部门为前提。调离后即使是本人数据或公共目录也不能继续经岗位访问。
        tree = DepartmentTree() if any(
            g.scope in (Grant.Scope.CUSTOM, Grant.Scope.DEPT, Grant.Scope.DEPT_AND_CHILD)
            or (g.role.is_builtin and g.role.code in JOB_CODES) for g in grants
        ) else None
        qualified = []
        for grant in grants:
            if grant.role.is_builtin and grant.role.code in JOB_CODES and user.department_id not in tree.valid:
                continue
            if grant.scope not in spec.scopes_for(action) or (action_spec.is_sensitive and not grant.role.is_protected):
                continue
            if grant.scope == Grant.Scope.ALL:
                area = Area(all_records=True)
            elif grant.scope == Grant.Scope.SELF:
                area = Area(owners=frozenset({user.pk}))
            elif grant.scope == Grant.Scope.CUSTOM:
                area = Area(departments=frozenset(item.department_id for item in grant.departments.all() if item.department_id in tree.valid))
            elif grant.scope == Grant.Scope.DEPT:
                area = Area(departments=frozenset({user.department_id}) if user.department_id in tree.valid else frozenset())
            elif grant.scope == Grant.Scope.DEPT_AND_CHILD:
                area = Area(departments=tree.children(user.department_id))
            else:
                continue
            if not area.empty:
                qualified.append((grant, area))
        return Resolved(user, spec, action_spec, tuple(qualified))

    def require_action(self, resource, action):
        """入口仅检查存在有效动作范围，对象和字段仍需随后检查。"""
        if not self._resolve(resource, action).grants:
            raise PolicyDenied("action")

    def create_capabilities(self, resource, field_names, *, action="create"):
        """返回当前账号至少在某个有效范围可申请写入的字段；提交时再次核验目标及字段。"""
        try:
            resolved = self._resolve(resource, action)
        except PolicyDenied as error:
            if error.reason in {"module", "action"}:
                return {"can_create": False, "create_fields": []}
            raise
        offered = set(field_names)
        fields = []
        if resolved.action.allows_write:
            for field in resolved.spec.fields:
                if field.key in offered and any(self._writable(grant, field, resource) for grant, _ in resolved.grants):
                    fields.append(field.key)
        return {"can_create": bool(resolved.action.allows_write and resolved.grants), "create_fields": fields}

    def scope(self, resource, action):
        """返回只绑定当前资源和动作的句柄，不返回可跨请求复用的 Grant 快照。"""
        self._resolve(resource, action)
        return ScopedAccess(self, resource, action)

    def _context(self, spec, record):
        """仅接受服务端原始对象/Ownership，经模块回调取得范围所需的上下文。"""
        if type(record) is Ownership:
            return _ownership(record)
        if spec.adapter.query_model is not None and not isinstance(record, spec.adapter.query_model):
            raise PolicyDenied("context")
        try:
            return _ownership(spec.adapter.object_context(record))
        except PolicyDenied:
            raise
        except Exception as error:
            raise PolicyDenied("context") from error

    def _eligible(self, resolved, record):
        """先筛选覆盖本记录的 Grant，空集合直接拒绝，字段不得从其他范围补权。"""
        ownership = self._context(resolved.spec, record)
        adapter = resolved.spec.adapter
        if adapter.self_view_filter is not None and any(area.owners for _, area in resolved.grants):
            # 仅实际持久化记录可提供关联本人读权。客户端、目标归属及部门摘要均不能提供一条排班。
            is_owner = False
            if isinstance(record, adapter.query_model) and record.pk:
                condition = adapter.self_view_filter(resolved.user.pk)
                if not isinstance(condition, Q) or not condition.children:
                    raise PolicyDenied("context")
                is_owner = adapter.query_model.objects.filter(condition, pk=record.pk).exists()
            ownership = Ownership(department_id=ownership.department_id, owner_user_id=resolved.user.pk if is_owner else None)
        grants = tuple(grant for grant, area in resolved.grants if area.covers(ownership))
        if not grants:
            raise PolicyDenied()
        return grants

    def require_object(self, resource, action, record):
        """模块提供服务端原始对象/上下文，不能把请求体冒充记录归属。"""
        resolved = self._resolve(resource, action)
        self._eligible(resolved, record)

    def require_create(self, resource, validated_target, *, action="create"):
        """新增或导入检查后端验证的目标，import 不借用 create 的权限。"""
        resolved = self._resolve(resource, action)
        if not resolved.action.allows_write:
            raise PolicyDenied("action")
        try:
            target = _ownership(resolved.spec.adapter.target_context(validated_target))
        except PolicyDenied:
            raise
        except Exception as error:
            raise PolicyDenied("context") from error
        self._eligible(resolved, target)
        return target

    def _field_policy(self, grant, field, resource):
        code = f"{resource}.field.{field.key}"
        return next((item for item in grant.fields.all() if (
            item.permission.code == code and item.permission.kind == Permission.Kind.FIELD
            and item.permission.resource_id == grant.permission.resource_id
            and item.permission.is_sensitive == field.is_sensitive
        )), None)

    def _state(self, grant, field, resource):
        policy = self._field_policy(grant, field, resource)
        state = policy.read_state if policy else GrantField.ReadState.HIDDEN
        if state not in GrantField.ReadState.values:
            return GrantField.ReadState.HIDDEN
        if state == GrantField.ReadState.PLAIN and field.is_sensitive and not grant.role.is_protected:
            return GrantField.ReadState.HIDDEN
        if state == GrantField.ReadState.MASKED and field.masker is None:
            return GrantField.ReadState.HIDDEN
        return state

    def read_fields(self, resource, action, record):
        """按覆盖当前记录的 Grant 求最高读取态；内部/未声明字段始终不输出。"""
        resolved = self._resolve(resource, action)
        grants = self._eligible(resolved, record)
        if self._page is not None:
            # 只有覆盖本行的授权组合完全一致时才共享字段状态，不按部门拼接不同来源的权限。
            key = resource, action, tuple(grant.pk for grant in grants)
            if key not in self._page.states:
                self._page.states[key] = self._read_states(resource, resolved, grants)
            return self._page.states[key]
        return self._read_states(resource, resolved, grants)

    def _read_states(self, resource, resolved, grants):
        """只计算本行已命中授权的字段状态，脱敏与审计仍由每条记录的 project 执行。"""
        priority = {"HIDDEN": 0, "MASKED": 1, "PLAIN": 2}
        result = {}
        for field in resolved.spec.fields:
            if field.classification == FieldClass.PUBLIC:
                state = GrantField.ReadState.PLAIN
            elif field.classification == FieldClass.INTERNAL:
                state = GrantField.ReadState.HIDDEN
            else:
                state = max((self._state(grant, field, resource) for grant in grants), key=lambda value: priority.get(value, 0))
            result[field.key] = state
        return MappingProxyType(result)

    def departments_with_access(self, resource, action, *, plain_fields=(), writable_fields=()):
        """批量求同一动作的部门范围，明读或可写条件分别核验并取交集。"""
        resolved = self._resolve(resource, action)
        # None 表示 ALL；本人范围不提供部门归属。先在内存求交，每个子查询至多带一个部门 IN。
        area = _union(area for _, area in resolved.grants)
        allowed = None if area.all_records else area.departments
        declared = {field.key: field for field in resolved.spec.fields}
        for key in plain_fields:
            field = declared.get(key)
            if field is None or field.classification == FieldClass.INTERNAL:
                raise PolicyDenied("field")
            if field.classification == FieldClass.PUBLIC:
                continue
            if allowed == frozenset():
                return Department.objects.none()
            plain = _union(area for grant, area in resolved.grants if self._state(grant, field, resource) == "PLAIN")
            if not plain.all_records:
                allowed = plain.departments if allowed is None else allowed & plain.departments
        for key in writable_fields:
            field = declared.get(key)
            if field is None:
                raise PolicyDenied("field")
            if not resolved.action.allows_write or allowed == frozenset():
                return Department.objects.none()
            writable = _union(area for grant, area in resolved.grants if self._writable(grant, field, resource))
            if not writable.all_records:
                allowed = writable.departments if allowed is None else allowed & writable.departments
        departments = Department.objects.order_by()
        return departments if allowed is None else departments.filter(pk__in=allowed)

    def project(self, resource, action, record, values, *, plain_loaders=None):
        """明文授权后才调用对应的受控读取器。脱敏可直接使用后端提供的占位值。"""
        states = self.read_fields(resource, action, record)
        spec = self.catalog.resources[resource]
        result, sensitive = {}, 0
        for field in spec.fields:
            state = states[field.key]
            if state == GrantField.ReadState.HIDDEN or field.key not in values:
                continue
            value = values[field.key]
            if state == GrantField.ReadState.MASKED:
                try:
                    value = field.masker(value)
                except Exception as error:
                    raise PolicyDenied("field") from error
            elif plain_loaders and field.key in plain_loaders:
                value = plain_loaders[field.key](record)
            result[field.key] = _scalar(value)
            sensitive += bool(field.is_sensitive)
        if sensitive:
            from apps.infra.services.authorization_audit import record_read
            record_read(actor=self.current_user(), resource=resource, action=action, target=getattr(record, "pk", None))
        return result

    def _writable(self, grant, field, resource):
        """写入能力提示与提交复核使用相同的字段声明、角色保护及 GrantField。"""
        if not field.writable or (field.is_sensitive and not grant.role.is_protected):
            return False
        permission = self._field_policy(grant, field, resource)
        return bool(permission and permission.can_write)

    def object_write_fields(self, resource, action, record, field_names):
        """取得具体记录当前动作可写的字段，超范围与无动作统一拒绝。"""
        resolved = self._resolve(resource, action)
        grants = self._eligible(resolved, record)
        if not resolved.action.allows_write:
            return []
        offered = set(field_names)
        return [field.key for field in resolved.spec.fields
                if field.key in offered and any(self._writable(grant, field, resource) for grant in grants)]

    def require_write_fields(self, resource, action, record, fields):
        """读写独立且逐字段检查，任何未知或未授权字段拒绝整个操作。"""
        resolved = self._resolve(resource, action)
        grants = self._eligible(resolved, record)
        if not resolved.action.allows_write:
            raise PolicyDenied("field")
        declared = {field.key: field for field in resolved.spec.fields}
        for key in fields:
            field = declared.get(key)
            if field is None or not any(self._writable(grant, field, resource) for grant in grants):
                raise PolicyDenied("field")

    def require_update(self, resource, action, record, validated_values):
        """原范围、原记录写字段及最终目标范围同时通过，不从客户端获取授权结论。"""
        self.require_write_fields(resource, action, record, validated_values.keys())
        adapter = self.catalog.resources[resource].adapter
        if adapter.update_context is None:
            raise PolicyDenied("context")
        try:
            target = _ownership(adapter.update_context(record, validated_values))
        except PolicyDenied:
            raise
        except Exception as error:
            raise PolicyDenied("context") from error
        self.require_object(resource, action, target)

    def require_query_fields(self, resource, action, fields):
        """过滤/排序等只允许在整个授权范围均明文的字段，不能用隐藏字段推断。"""
        resolved = self._resolve(resource, action)
        if not resolved.grants:
            raise PolicyDenied("action")
        whole = _union(tuple(area for _, area in resolved.grants))
        declared = {field.key: field for field in resolved.spec.fields}
        for key in fields:
            field = declared.get(key)
            if field is None or field.classification == FieldClass.INTERNAL:
                raise PolicyDenied("field")
            if field.classification == FieldClass.PUBLIC:
                continue
            plain = _union(tuple(area for grant, area in resolved.grants if self._state(grant, field, resource) == "PLAIN"))
            if not plain.all_records and (whole.all_records or not whole.departments <= plain.departments or not whole.owners <= plain.owners):
                raise PolicyDenied("field")

    def menus(self):
        """导航只合并当前有效角色的显式菜单，不推导任何 API 动作权限。"""
        user = self.current_user()
        visible = {}
        rows = RoleMenu.objects.filter(role__users=user, role__is_active=True, permission__kind="MENU",
                                       permission__resource__module__enabled=True).select_related(
                                           "permission__resource__module", "permission__parent", "role")
        valid_department = None
        for row in rows:
            if row.role.is_builtin and row.role.code in JOB_CODES:
                if valid_department is None:
                    valid_department = user.department_id in DepartmentTree().valid
                if not valid_department:
                    continue
            permission = row.permission
            if permission.code in visible:
                continue
            try:
                spec = published_spec(permission.resource, self.catalog)
            except PermissionDenied:
                continue
            if permission.code == f"{permission.resource.code}.menu.{permission.key}" and any(menu.key == permission.key for menu in spec.menus):
                visible[permission.code] = {
                    "code": permission.code, "name": permission.name, "path": permission.path,
                    "parent": permission.parent.code if permission.parent else None, "sort_order": permission.sort_order,
                }
        for value in visible.values():
            if value["parent"] not in visible:
                value["parent"] = None
        return sorted(visible.values(), key=lambda value: (value["sort_order"], value["code"]))

    def require_delegation(self, role, operation, *, target_user=None, fields=()):
        """管理动作、写字段、显式委派及全部受影响成员同时检查。"""
        from apps.core.models import User
        from apps.rbac.models import Role, RoleDelegation
        user = self.current_user()
        role = Role.objects.filter(pk=getattr(role, "pk", None)).first()
        if role is None:
            raise PolicyDenied("delegation")
        if operation not in {"assign", "edit"}:
            raise PolicyDenied("delegation")
        if user.is_superuser:
            return
        if role.is_protected or role.is_builtin:
            raise PolicyDenied("delegation")
        self.require_object("rbac.role", operation, role)
        self.require_write_fields("rbac.role", operation, role, fields or {"members"})
        capability = "can_assign" if operation == "assign" else "can_edit"
        if not RoleDelegation.objects.filter(manager_role__users=user, manager_role__is_active=True,
                                             target_role=role, **{capability: True}).exists():
            raise PolicyDenied("delegation")
        # 受保护管理角色不可由普通角色承载，因此不允许普通管理员改到其他管理者或自身。
        if target_user is not None and not self.assignable_users().filter(pk=target_user.pk).exists():
            raise PolicyDenied("delegation")
        protected_users = User.objects.filter(Q(is_superuser=True) | Q(roles__is_protected=True)).values("pk")
        if operation == "edit" and role.users.filter(pk__in=protected_users).exists():
            raise PolicyDenied("delegation")

    def assignable_users(self):
        """普通委派共用成员保护过滤；停用保护角色仍保护其成员，停用账号可供移除。

        此过滤不授予读取范围或字段，调用方还须通过相应资源的 scope/project。
        """
        from apps.core.models import User
        user = self.current_user()
        protected = User.objects.filter(Q(is_superuser=True) | Q(roles__is_protected=True)).values("pk")
        return User.objects.exclude(pk=user.pk).exclude(pk__in=protected)


def for_user(actor, *, catalog=None):
    """可信已认证账号构建当前上下文，返回 PolicyContext；缺失/过期身份拒绝。"""
    catalog = get_catalog() if catalog is None else catalog
    if type(catalog) is not Catalog:
        raise PolicyDenied("context")
    return PolicyContext(actor, catalog)
