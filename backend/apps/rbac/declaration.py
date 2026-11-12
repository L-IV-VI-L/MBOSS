"""平台角色管理声明；管理能力受保护，不能被普通委派角色再次转授。"""

from django.db.models import Q

from apps.core.models import User
from apps.rbac.models import Role
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership, OwnershipAdapter, ResourceSpec


def role_context(role):
    """角色管理只支持 ALL，不用员工部门来冒充角色的归属。"""
    return Ownership()


def role_target(values):
    """元信息不改变归属，授权内容仍由受信任超级控制面管理。"""
    return Ownership()


def member_context(user):
    """成员只读归属使用当前账号部门，不映射 HR 员工或任职历史。"""
    return Ownership(department_id=user.department_id)


def member_departments(departments):
    """仅消费平台已解析的有效部门集合，不接受客户端条件表达式。"""
    return Q(department_id__in=departments)


MODULE = ModuleSpec("rbac", "权限管理", (
    ResourceSpec(
        key="role", name="权限角色", ownership_key="rbac.role.v1",
        adapter=OwnershipAdapter(role_context, role_target, query_model=Role), scopes=frozenset({"ALL"}),
        actions=(
            ActionSpec("view", "查看委派角色", is_sensitive=True),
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
        menus=(MenuSpec("delegated", "受限角色管理", path="/delegated-roles"),),
    ),
    ResourceSpec(
        key="member", name="委派成员候选", ownership_key="rbac.member.department.v1",
        adapter=OwnershipAdapter(member_context, role_target, department_filter=member_departments, query_model=User),
        scopes=frozenset({"ALL", "DEPT", "DEPT_AND_CHILD", "CUSTOM"}),
        actions=(ActionSpec("view", "查看委派成员与候选", is_sensitive=True),),
        fields=(
            FieldSpec("id", "标识", FieldClass.PUBLIC),
            FieldSpec("username", "登录名", FieldClass.CONTROLLED),
            FieldSpec("display_name", "显示名称", FieldClass.CONTROLLED),
            FieldSpec("is_active", "账号状态", FieldClass.CONTROLLED),
        ),
    ),
))
