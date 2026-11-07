"""平台角色管理声明；管理能力受保护，不能被普通委派角色再次转授。"""

from apps.rbac.models import Role
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec


def role_context(role):
    """角色管理只支持 ALL，不用员工部门来冒充角色的归属。"""
    return Ownership()


def role_target(values):
    """元信息不改变归属，授权内容仍由受信任超级控制面管理。"""
    return Ownership()


MODULE = ModuleSpec("rbac", "权限管理", (
    ResourceSpec(
        key="role", name="权限角色", ownership_key="rbac.role.v1",
        adapter=OwnershipAdapter(role_context, role_target, query_model=Role), scopes=frozenset({"ALL"}),
        actions=(
            ActionSpec("assign", "分配普通角色", is_sensitive=True, allows_write=True, state_rule="同时满足显式委派和目标保护规则"),
            ActionSpec("edit", "维护普通角色元信息", is_sensitive=True, allows_write=True, state_rule="仅允许委派内名称说明启停，不改变授权"),
        ),
        fields=(
            FieldSpec("id", "标识", FieldClass.PUBLIC),
            FieldSpec("name", "名称", FieldClass.CONTROLLED, writable=True),
            FieldSpec("description", "说明", FieldClass.CONTROLLED, writable=True),
            FieldSpec("is_active", "启停", FieldClass.CONTROLLED, writable=True),
            FieldSpec("members", "成员", FieldClass.CONTROLLED, writable=True, is_sensitive=True),
        ),
    ),
))
