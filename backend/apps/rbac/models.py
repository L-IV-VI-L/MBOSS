from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from apps.infra.model_base import TimestampedModel


class Module(TimestampedModel):
    code = models.SlugField(max_length=32, unique=True)
    name = models.CharField(max_length=64)
    version = models.CharField(max_length=32, default="0.1.0")
    enabled = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=100)


class Resource(TimestampedModel):
    module = models.ForeignKey(Module, on_delete=models.PROTECT, related_name="resources")
    code = models.CharField(max_length=96, unique=True)
    name = models.CharField(max_length=64)

    def clean(self):
        super().clean()
        if self.module_id and not self.code.startswith(self.module.code + "."):
            raise ValidationError({"code": "资源标识必须带所属模块前缀。"})


class Permission(TimestampedModel):
    class Kind(models.TextChoices):
        MENU = "MENU", "菜单"
        ACTION = "ACTION", "动作"
        FIELD = "FIELD", "字段"

    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="permissions")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    key = models.SlugField(max_length=48)
    code = models.CharField(max_length=160, unique=True)
    name = models.CharField(max_length=64)
    is_sensitive = models.BooleanField(default=False)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    path = models.CharField(max_length=200, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["resource", "kind", "key"], name="rbac_perm_resource_kind_key"),
            models.CheckConstraint(condition=Q(kind__in=["MENU", "ACTION", "FIELD"]), name="rbac_perm_kind_valid"),
            models.CheckConstraint(condition=Q(kind="MENU") | (Q(path="") & Q(parent__isnull=True)), name="rbac_perm_menu_attributes"),
        ]

    def clean(self):
        super().clean()
        if self.resource_id:
            expected = f"{self.resource.code}.{self.kind.lower()}.{self.key}"
            if self.code != expected:
                raise ValidationError({"code": "权限 code 必须为资源.kind.key。"})
        if self.parent_id:
            seen = {self.pk} if self.pk is not None else set()
            node = self.parent
            while node is not None:
                if node.pk in seen:
                    raise ValidationError({"parent": "菜单层级不能形成循环。"})
                seen.add(node.pk)
                if node.kind != self.Kind.MENU or node.resource.module_id != self.resource.module_id:
                    raise ValidationError({"parent": "上级必须为同模块菜单。"})
                node = node.parent


class Role(TimestampedModel):
    code = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=64)
    is_active = models.BooleanField(default=True)
    is_builtin = models.BooleanField(default=False)
    is_protected = models.BooleanField(default=True)
    description = models.CharField(max_length=255, blank=True)


class UserRole(TimestampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.ForeignKey(Role, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "role"], name="rbac_user_role_unique")]


class RoleMenu(TimestampedModel):
    role = models.ForeignKey(Role, on_delete=models.CASCADE)
    permission = models.ForeignKey(Permission, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["role", "permission"], name="rbac_role_menu_unique")]

    def clean(self):
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.MENU:
            raise ValidationError({"permission": "菜单授权只能关联 MENU。"})


class Grant(TimestampedModel):
    class Scope(models.TextChoices):
        ALL = "ALL", "全公司"
        CUSTOM = "CUSTOM", "指定部门"
        DEPT = "DEPT", "本部门"
        DEPT_AND_CHILD = "DEPT_AND_CHILD", "本部门及下级"
        SELF = "SELF", "仅本人"

    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="grants")
    permission = models.ForeignKey(Permission, on_delete=models.PROTECT, related_name="grants")
    scope = models.CharField(max_length=16, choices=Scope.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["role", "permission", "scope"], name="rbac_grant_role_action_scope"),
            models.CheckConstraint(condition=Q(scope__in=["ALL", "CUSTOM", "DEPT", "DEPT_AND_CHILD", "SELF"]), name="rbac_grant_scope_valid"),
        ]

    def clean(self):
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.ACTION:
            raise ValidationError({"permission": "操作授权只能关联 ACTION。"})


class GrantDepartment(TimestampedModel):
    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="departments")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["grant", "department"], name="rbac_grant_dept_unique")]

    def clean(self):
        super().clean()
        if self.grant_id and self.grant.scope != Grant.Scope.CUSTOM:
            raise ValidationError({"grant": "只有 CUSTOM 授权可配置指定部门。"})


class GrantField(TimestampedModel):
    class ReadState(models.TextChoices):
        PLAIN = "PLAIN", "明文"
        MASKED = "MASKED", "脱敏"
        HIDDEN = "HIDDEN", "隐藏"

    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="fields")
    permission = models.ForeignKey(Permission, on_delete=models.PROTECT)
    read_state = models.CharField(max_length=16, choices=ReadState.choices, default=ReadState.HIDDEN)
    can_write = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["grant", "permission"], name="rbac_grant_field_unique"),
            models.CheckConstraint(condition=Q(read_state__in=["PLAIN", "MASKED", "HIDDEN"]), name="rbac_field_state_valid"),
        ]

    def clean(self):
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.FIELD:
            raise ValidationError({"permission": "字段策略只能关联 FIELD。"})
        if self.permission_id and self.grant_id and self.permission.resource_id != self.grant.permission.resource_id:
            raise ValidationError({"permission": "字段与动作必须属于同一资源。"})


class RoleDelegation(TimestampedModel):
    manager_role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="delegations")
    target_role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="delegated_to")
    can_assign = models.BooleanField(default=False)
    can_edit = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["manager_role", "target_role"], name="rbac_delegation_unique"),
            models.CheckConstraint(condition=~Q(manager_role=F("target_role")), name="rbac_delegation_not_self"),
            models.CheckConstraint(condition=Q(can_assign=True) | Q(can_edit=True), name="rbac_delegation_has_action"),
        ]

    def clean(self):
        super().clean()
        if self.target_role_id and self.target_role.is_protected:
            raise ValidationError({"target_role": "受保护角色不可委派给普通角色管理。"})
