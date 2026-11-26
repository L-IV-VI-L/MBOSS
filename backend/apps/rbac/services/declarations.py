"""模块权限的代码声明与完整校验；本模块不访问数据库、不执行授权。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models import Model

from apps.rbac.validators import identifier_validator


SCOPES = frozenset({"ALL", "DEPT", "DEPT_AND_CHILD", "CUSTOM", "SELF"})
BASE_ACTIONS = frozenset({"view", "create", "update", "delete", "import", "export", "download"})
CONTROL_MODULE = "platform"


class CatalogError(ValueError):
    """表示目录声明或已发布目录不兼容；消息不携带业务明文。"""


class CatalogConflict(CatalogError):
    """已发布的目录需要显式迁移，不能通过普通同步覆盖。"""


class FieldClass(StrEnum):
    """区分公开基础字段、需要策略判定的字段和禁止输出的内部字段。"""

    PUBLIC = "PUBLIC"
    CONTROLLED = "CONTROLLED"
    INTERNAL = "INTERNAL"


@dataclass(frozen=True, slots=True)
class Ownership:
    """模块从服务端记录或已校验目标取得的账号及部门归属。"""

    department_id: int | None = None
    owner_user_id: int | None = None


@dataclass(frozen=True, slots=True)
class OwnershipAdapter:
    """声明归属读取与查询过滤能力；回调仅来自可信项目代码。

    对象与新增目标必须均可解析；部门/所有者过滤器按支持范围提供。
    这里只定义协议，回调正确性由接入测试及后续统一策略服务验证。
    """

    object_context: Callable[[object], Ownership]
    target_context: Callable[[Mapping[str, object]], Ownership]
    department_filter: Callable[[frozenset[int]], Q] | None = None
    owner_filter: Callable[[int], Q] | None = None
    # ORM 范围只能过滤显式绑定的模型；非 ORM 资源可只使用对象上下文检查。
    query_model: type[Model] | None = None
    update_context: Callable[[object, Mapping[str, object]], Ownership] | None = None
    # 多人排班等业务关系仅用于 view 的本人范围，列表和单条都使用同一条件。
    self_view_filter: Callable[[int], Q] | None = None


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """独立动作；允许写字段必须显式声明，查看不隐含导出或修改。"""

    key: str
    name: str
    is_sensitive: bool = False
    allows_write: bool = False
    state_rule: str = ""


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """声明 API 字段分类；writable 表示可被客户端申请写入，不等于已授权。"""

    key: str
    name: str
    classification: FieldClass
    writable: bool = False
    is_sensitive: bool = False
    masker: Callable[[object], object] | None = None

    @property
    def needs_permission(self):
        """所有受控字段及所有可写字段均生成 FIELD 目录。"""
        return self.classification == FieldClass.CONTROLLED or self.writable


@dataclass(frozen=True, slots=True)
class MenuSpec:
    """页面入口声明；parent 引用同模块菜单完整 code，不授予 API 权限。"""

    key: str
    name: str
    path: str = ""
    parent: str | None = None
    sort_order: int = 0


@dataclass(frozen=True, slots=True)
class ResourceSpec:
    """稳定资源声明；ownership_key 由模块维护，归属语义变更需显式迁移。"""

    key: str
    name: str
    ownership_key: str
    adapter: OwnershipAdapter
    scopes: frozenset[str]
    actions: tuple[ActionSpec, ...]
    fields: tuple[FieldSpec, ...]
    menus: tuple[MenuSpec, ...] = ()

    def scopes_for(self, action):
        if self.adapter.self_view_filter is not None and action != "view":
            return self.scopes - {"SELF"}
        return self.scopes

    def definition(self):
        """生成可持久化的语义摘要，不保存函数、SQL 或可执行表达式。"""
        return {
            "contract_version": 1,
            **({"self_scope_view_only": True} if self.adapter.self_view_filter is not None else {}),
            "ownership_key": self.ownership_key,
            "scopes": sorted(self.scopes),
            "actions": {
                action.key: {
                    "allows_write": action.allows_write, "state_rule": action.state_rule,
                    "is_sensitive": action.is_sensitive,
                }
                for action in self.actions
            },
            "fields": {
                field.key: {
                    "classification": field.classification.value,
                    "writable": field.writable,
                    "is_sensitive": field.is_sensitive,
                    "has_masker": field.masker is not None,
                }
                for field in self.fields
            },
        }


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    """可信代码中的模块声明，不提供 enabled 或角色种子配置。"""

    code: str
    name: str
    resources: tuple[ResourceSpec, ...]
    version: str = "0.1.0"
    contract_version: int = 1
    sort_order: int = 100


@dataclass(frozen=True, slots=True)
class Catalog:
    """完整校验后才可使用的只读声明集合；不缓存数据库中的模块开关。"""

    modules: Mapping[str, ModuleSpec]
    resources: Mapping[str, ResourceSpec]


def _text(value, limit, label, *, blank=False):
    """限制声明长度和空值，异常只包含固定标签。"""
    if not isinstance(value, str) or len(value) > limit or (not blank and not value.strip()):
        raise CatalogError(f"{label}为空、类型错误或超过长度限制。")


def _identifier(value, limit, label):
    """复用模型编码语法，避免声明与落库采用不同规则。"""
    _text(value, limit, label)
    try:
        identifier_validator(value)
    except ValidationError as error:
        raise CatalogError(f"{label}不符合稳定编码规范。") from error


def _items(values, item_type, label, *, key_limit=48):
    """只接受不可变声明，避免校验后被调用方原地更改。"""
    if not isinstance(values, tuple) or any(type(value) is not item_type for value in values):
        raise CatalogError(f"{label}必须为指定声明类型的 tuple。")
    keys = [value.key for value in values]
    if any(not isinstance(key, str) for key in keys) or len(set(keys)) != len(keys):
        raise CatalogError(f"{label}存在非法或重复 key。")
    for value in values:
        _identifier(value.key, key_limit, label)
        _text(value.name, 64, label)


def _validate_resource(resource):
    """检查范围适配、字段分类和动作边界；不调用模块回调或查询数据。"""
    _text(resource.ownership_key, 96, "归属版本标识")
    if not isinstance(resource.scopes, frozenset) or not resource.scopes or not resource.scopes <= SCOPES:
        raise CatalogError("资源范围必须为非空 frozenset，且只包含 v1 支持的范围。")
    adapter = resource.adapter
    if type(adapter) is not OwnershipAdapter or not callable(adapter.object_context) or not callable(adapter.target_context):
        raise CatalogError("资源必须提供对象及新增目标归属适配器。")
    if adapter.query_model is not None and (not isinstance(adapter.query_model, type) or not issubclass(adapter.query_model, Model)):
        raise CatalogError("查询适配器只能绑定 Django 模型类型。")
    if adapter.update_context is not None and not callable(adapter.update_context):
        raise CatalogError("修改目标归属适配器必须为代码回调。")
    if resource.scopes & {"DEPT", "DEPT_AND_CHILD", "CUSTOM"} and not callable(adapter.department_filter):
        raise CatalogError("部门范围缺少查询适配器。")
    if adapter.self_view_filter is not None and (
        not callable(adapter.self_view_filter) or adapter.query_model is None or adapter.owner_filter is not None
        or "SELF" not in resource.scopes
    ):
        raise CatalogError("关系型本人查询须独立声明 ORM 只读过滤器。")
    if "SELF" in resource.scopes and not callable(adapter.owner_filter or adapter.self_view_filter):
        raise CatalogError("SELF 范围缺少账号所有者查询适配器。")
    _items(resource.actions, ActionSpec, "动作")
    _items(resource.fields, FieldSpec, "字段")
    _items(resource.menus, MenuSpec, "菜单")
    if not resource.actions:
        raise CatalogError("资源至少需要一个显式动作。")
    for action in resource.actions:
        if type(action.is_sensitive) is not bool or type(action.allows_write) is not bool:
            raise CatalogError("动作敏感和写入标记必须为 bool。")
        _text(action.state_rule, 255, "动作状态规则", blank=True)
        if action.key in {"list", "detail"}:
            raise CatalogError("列表和详情统一使用 view 动作。")
        if action.key not in BASE_ACTIONS and not action.state_rule.strip():
            raise CatalogError("业务自定义动作必须说明状态前提。")
        if action.key in {"view", "export", "download"} and action.allows_write:
            raise CatalogError("读取动作不能开启字段写入。")
    for field in resource.fields:
        if type(field.classification) is not FieldClass:
            raise CatalogError("字段必须显式使用 FieldClass 分类。")
        if type(field.writable) is not bool or type(field.is_sensitive) is not bool:
            raise CatalogError("字段敏感和写入标记必须为 bool。")
        if field.classification == FieldClass.PUBLIC and field.is_sensitive:
            raise CatalogError("敏感字段不能声明为公开基础字段。")
        if field.classification == FieldClass.INTERNAL and field.writable:
            raise CatalogError("内部字段不能接受客户端写入。")
        if field.masker is not None and (not callable(field.masker) or field.classification != FieldClass.CONTROLLED):
            raise CatalogError("脱敏器必须为受控字段的代码回调。")


def build_catalog(declarations):
    """验证全部模块后返回 Catalog；任一冲突使整个构建失败，不产生部分注册。

    仅接收项目可信代码的 ModuleSpec tuple。错误抛出 CatalogError；
    不导入请求指定路径，也不读取/写入数据库。
    """
    if not isinstance(declarations, tuple) or any(type(item) is not ModuleSpec for item in declarations):
        raise CatalogError("模块配置必须为 ModuleSpec tuple。")
    modules, resources, menus = {}, {}, {}
    for module in declarations:
        _identifier(module.code, 32, "模块编码")
        _text(module.name, 64, "模块名称")
        _text(module.version, 32, "模块版本")
        if type(module.contract_version) is not int or module.contract_version != 1:
            raise CatalogError("仅支持权限契约版本 1。")
        if module.code == CONTROL_MODULE or module.code in modules:
            raise CatalogError("模块编码重复或占用了平台控制记录。")
        if type(module.sort_order) is not int or not 0 <= module.sort_order <= 2147483647:
            raise CatalogError("模块排序必须为非负整数。")
        _items(module.resources, ResourceSpec, "资源", key_limit=96)
        modules[module.code] = module
        for resource in module.resources:
            code = f"{module.code}.{resource.key}"
            _text(code, 96, "资源完整编码")
            _validate_resource(resource)
            resources[code] = resource
            for kind, entries in (("action", resource.actions), ("field", resource.fields), ("menu", resource.menus)):
                for entry in entries:
                    _text(f"{code}.{kind}.{entry.key}", 160, "权限完整编码")
            for menu in resource.menus:
                _text(menu.path, 200, "菜单路径", blank=True)
                if menu.path and (not menu.path.startswith("/") or menu.path.startswith("//") or "\\" in menu.path):
                    raise CatalogError("菜单路径必须为站内绝对路径。")
                if type(menu.sort_order) is not int or not 0 <= menu.sort_order <= 2147483647:
                    raise CatalogError("菜单排序必须为非负整数。")
                if menu.parent is not None:
                    _text(menu.parent, 160, "上级菜单")
                menus[f"{code}.menu.{menu.key}"] = (module.code, menu)
    for code, (module_code, menu) in menus.items():
        seen = {code}
        parent = menu.parent
        while parent is not None:
            if parent not in menus or menus[parent][0] != module_code or parent in seen:
                raise CatalogError("菜单上级缺失、跨模块或存在循环。")
            seen.add(parent)
            parent = menus[parent][1].parent
    return Catalog(MappingProxyType(modules), MappingProxyType(resources))
