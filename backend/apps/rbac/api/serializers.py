"""管理接口的嵌套输入白名单；授权内容转换为统一服务的不可变规则。"""

from rest_framework import serializers

from apps.core.api.serializers import StrictSerializer
from apps.rbac.models import Grant, GrantField, Module, Permission, Role, RoleDelegation
from apps.rbac.services.authorization import FieldRule, GrantRule
from apps.rbac.services.workbench import ROLE_CODE


class RoleCreateInput(StrictSerializer):
    """只创建空角色，不允许通过提交成员或内置标记复制管理能力。"""
    code = serializers.SlugField(max_length=64)
    name = serializers.CharField(max_length=64)
    description = serializers.CharField(max_length=255, allow_blank=True, required=False)
    protected = serializers.BooleanField(default=True)


class RoleUpdateInput(StrictSerializer):
    """普通元信息更新与授权配置入口分离。"""
    name = serializers.CharField(max_length=64, required=False)
    description = serializers.CharField(max_length=255, allow_blank=True, required=False)
    is_active = serializers.BooleanField(required=False)


class ProtectionInput(StrictSerializer):
    """保护标记单独提交，服务仍检查敏感能力及委派反向关系。"""
    protected = serializers.BooleanField()


class MemberSearchInput(StrictSerializer):
    """用请求体接收账号查询词，分页与加载更多共用。"""
    query = serializers.CharField(max_length=64, allow_blank=True)
    page = serializers.IntegerField(min_value=1, max_value=1000000, default=1)


class RoleMembersInput(StrictSerializer):
    """每次仅增减一个角色，单账号的其他授权保留。"""
    user_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=100)
    operation = serializers.ChoiceField(choices=("add", "remove"))


class AccountRolesInput(StrictSerializer):
    """账号页提交新的角色集合和打开编辑时看到的原集合。"""
    role_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000)
    expected_role_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000)
    expected_department_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)


class FieldInput(StrictSerializer):
    """字段缺省隐藏且不可写，跨资源是否合法由统一服务检查。"""
    code = serializers.CharField(max_length=160)
    read_state = serializers.ChoiceField(choices=GrantField.ReadState.choices, default="HIDDEN")
    can_write = serializers.BooleanField(default=False)


class GrantInput(StrictSerializer):
    """单份动作范围不能拆成可跨动作拼接的全局字段策略。"""
    action = serializers.CharField(max_length=160)
    scope = serializers.ChoiceField(choices=Grant.Scope.choices)
    departments = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000, default=list)
    fields = FieldInput(many=True, max_length=1000, required=False, default=list)


class AuthorizationsInput(StrictSerializer):
    """PUT 是完整替换，必须同时给出 grants 和 menus；空数组明确表示撤销。"""
    grants = GrantInput(many=True, max_length=1000)
    menus = serializers.ListField(child=serializers.CharField(max_length=160), max_length=1000)

    def rules(self):
        """仅在校验成功后转换，保持服务只接受可信类型的边界。"""
        return tuple(GrantRule(
            action=item["action"], scope=item["scope"], departments=tuple(item["departments"]),
            fields=tuple(FieldRule(**field) for field in item["fields"]),
        ) for item in self.validated_data["grants"])


class DelegationInput(StrictSerializer):
    """两项能力必须明确提交，全部 false 通过服务回收关系。"""
    can_assign = serializers.BooleanField()
    can_edit = serializers.BooleanField()


class ModuleInput(StrictSerializer):
    """仅修改开关，不接受同步目录、声明路径或隐式授予权限。"""
    enabled = serializers.BooleanField()


class RoleOutput(serializers.ModelSerializer):
    """仅供超级控制面使用的角色元信息。"""
    managed = serializers.SerializerMethodField()

    def get_managed(self, role):
        return role.code == ROLE_CODE

    class Meta:
        model = Role
        fields = ("id", "code", "name", "description", "is_active", "is_builtin", "is_protected", "managed")


class DelegationOutput(serializers.ModelSerializer):
    """委派只包含关系标识和两项能力，不自动展开账号或权限。"""
    class Meta:
        model = RoleDelegation
        fields = ("manager_role_id", "target_role_id", "can_assign", "can_edit")


class ModuleOutput(serializers.ModelSerializer):
    """已发布模块状态的显式输出白名单。"""
    class Meta:
        model = Module
        fields = ("code", "name", "enabled")


class PermissionOutput(serializers.ModelSerializer):
    """目录只显示动作可选的范围，不暴露适配器及其查询条件。"""
    resource = serializers.CharField(source="resource.code")
    resource_name = serializers.CharField(source="resource.name")
    module = serializers.CharField(source="resource.module.code")
    module_name = serializers.CharField(source="resource.module.name")
    allows_write = serializers.SerializerMethodField()
    has_masker = serializers.SerializerMethodField()
    allowed_scopes = serializers.SerializerMethodField()

    def get_allows_write(self, obj):
        """分别标明操作是否支持写入、字段是否可写，供授权表单组合显示。"""
        definition = obj.resource.definition or {}
        if obj.kind == "ACTION":
            return bool(definition.get("actions", {}).get(obj.key, {}).get("allows_write"))
        return obj.kind == "FIELD" and bool(definition.get("fields", {}).get(obj.key, {}).get("writable"))

    def get_has_masker(self, obj):
        return obj.kind == "FIELD" and bool((obj.resource.definition or {}).get("fields", {}).get(obj.key, {}).get("has_masker"))

    def get_allowed_scopes(self, obj):
        definition = obj.resource.definition or {}
        if obj.kind != "ACTION" or obj.key not in definition.get("actions", {}):
            return []
        scopes = definition.get("scopes", [])
        if obj.key != "view" and definition.get("self_scope_view_only"):
            return [scope for scope in scopes if scope != "SELF"]
        return scopes

    class Meta:
        model = Permission
        fields = ("code", "resource", "resource_name", "module", "module_name", "kind", "key", "name",
                  "is_sensitive", "path", "parent_id", "sort_order", "allowed_scopes", "allows_write", "has_masker")
