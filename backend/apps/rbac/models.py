"""平台权限存储模型与结构校验；运行时授权由统一服务实现。"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from apps.infra.model_base import TimestampedModel
from apps.rbac.validators import identifier_validator, permission_code_validator, resource_code_validator


class Module(TimestampedModel):
    """维护稳定模块身份及开关，默认关闭以避免注册即开放业务。"""

    code = models.SlugField(max_length=32, unique=True, validators=[identifier_validator])
    name = models.CharField(max_length=64)
    version = models.CharField(max_length=32, default="0.1.0")
    enabled = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=100)


class Resource(TimestampedModel):
    """声明模块拥有的受控资源，归属不能跨模块混用。"""

    module = models.ForeignKey(Module, on_delete=models.PROTECT, related_name="resources")
    code = models.CharField(max_length=96, unique=True, validators=[resource_code_validator])
    name = models.CharField(max_length=64)
    # 已发布的范围、字段分类及归属版本摘要；不保存可执行表达式或权限结论。
    definition = models.JSONField(default=dict, blank=True)

    def clean(self):
        """校验目录前缀；已发布编码的变更由后续注册服务另行限制。"""
        super().clean()
        if self.module_id and not self.code.startswith(self.module.code + "."):
            raise ValidationError({"code": "资源标识必须带所属模块前缀。"})


class Permission(TimestampedModel):
    """统一保存菜单、动作和字段目录，不因目录存在自动授予访问权。"""

    class Kind(models.TextChoices):
        MENU = "MENU", "菜单"
        ACTION = "ACTION", "动作"
        FIELD = "FIELD", "字段"

    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="permissions")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    key = models.SlugField(max_length=48, validators=[identifier_validator])
    code = models.CharField(max_length=160, unique=True, validators=[permission_code_validator])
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
        """校验编码、菜单树及已有关联，防止目录修改使既有授权失配。"""
        super().clean()
        if self.resource_id:
            expected = f"{self.resource.code}.{self.kind.lower()}.{self.key}"
            if self.code != expected:
                raise ValidationError({"code": "权限 code 必须为资源.kind.key。"})
        if self.parent_id:
            # 从自身向上判重，同时约束上级为同模块菜单，避免循环和跨模块挂接。
            seen = {self.pk} if self.pk is not None else set()
            node = self.parent
            while node is not None:
                if node.pk in seen:
                    raise ValidationError({"parent": "菜单层级不能形成循环。"})
                seen.add(node.pk)
                if node.kind != self.Kind.MENU or node.resource.module_id != self.resource.module_id:
                    raise ValidationError({"parent": "上级必须为同模块菜单。"})
                node = node.parent
        if self.pk:
            # 不允许改类型后让既有动作、字段或菜单授权引用错误目录；普通 save 不自动执行本校验。
            if self.kind != self.Kind.MENU and (self.rolemenu_set.exists() or self.children.exists()):
                raise ValidationError({"kind": "仍被菜单授权或下级菜单引用，不能改为非菜单。"})
            if self.kind != self.Kind.ACTION and self.grants.exists():
                raise ValidationError({"kind": "仍被操作授权引用，不能改为非动作。"})
            if self.kind != self.Kind.FIELD and self.grantfield_set.exists():
                raise ValidationError({"kind": "仍被字段策略引用，不能改为非字段。"})
            if self.resource_id:
                if self.grantfield_set.exclude(grant__permission__resource_id=self.resource_id).exists():
                    raise ValidationError({"resource": "已有字段策略与目标资源不一致。"})
                if GrantField.objects.filter(grant__permission_id=self.pk).exclude(permission__resource_id=self.resource_id).exists():
                    raise ValidationError({"resource": "已有操作授权的字段与目标资源不一致。"})
            if self.is_sensitive:
                # 敏感标记升级也要反查旧授权，不能通过改目录属性给普通角色留下敏感能力。
                if self.grants.filter(role__is_protected=False).exists():
                    raise ValidationError({"is_sensitive": "普通角色仍持有此动作，不能直接标为敏感。"})
                if self.grantfield_set.filter(grant__role__is_protected=False).filter(
                    Q(read_state="PLAIN") | Q(can_write=True)
                ).exists():
                    raise ValidationError({"is_sensitive": "普通角色仍可明文读取或写入此字段，不能直接标为敏感。"})


class Role(TimestampedModel):
    """权限角色独立于业务岗位；敏感能力必须由受保护角色承载。"""

    code = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=64)
    is_active = models.BooleanField(default=True)
    is_builtin = models.BooleanField(default=False)
    is_protected = models.BooleanField(default=True)
    description = models.CharField(max_length=255, blank=True)

    def clean(self):
        """反查角色变更的关联影响；并发与发起人权限仍由事务服务检查。"""
        super().clean()
        if not self.pk:
            return
        if self.is_protected and self.delegated_to.exists():
            raise ValidationError({"is_protected": "角色仍作为普通委派目标，需先回收委派再设为受保护。"})
        if not self.is_protected and self.grants.filter(
            Q(permission__is_sensitive=True)
            | (Q(fields__permission__is_sensitive=True) & (Q(fields__read_state="PLAIN") | Q(fields__can_write=True)))
        ).exists():
            raise ValidationError({"is_protected": "角色仍持有敏感动作或敏感字段的明文/写入能力，不能降为普通角色。"})


class UserRole(TimestampedModel):
    """关联账号与权限角色；成员维护须经过后续受限委派服务。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.ForeignKey(Role, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "role"], name="rbac_user_role_unique")]


class RoleMenu(TimestampedModel):
    """控制菜单入口，不参与业务接口的动作授权。"""

    role = models.ForeignKey(Role, on_delete=models.CASCADE)
    permission = models.ForeignKey(Permission, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["role", "permission"], name="rbac_role_menu_unique")]

    def clean(self):
        """禁止将动作或字段目录误用为菜单。"""
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.MENU:
            raise ValidationError({"permission": "菜单授权只能关联 MENU。"})


class Grant(TimestampedModel):
    """将动作、数据范围和后续字段策略绑定为一份授权。"""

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
        """校验授权类型与变更后的关联，实际范围求值由策略引擎执行。"""
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.ACTION:
            raise ValidationError({"permission": "操作授权只能关联 ACTION。"})
        if self.role_id and self.permission_id and self.permission.is_sensitive and not self.role.is_protected:
            raise ValidationError({"role": "敏感动作只能授予受保护角色。"})
        if self.pk:
            if self.scope != self.Scope.CUSTOM and self.departments.exists():
                raise ValidationError({"scope": "仍有关联的指定部门，不能直接改为非 CUSTOM 范围。"})
            if self.permission_id and self.fields.exclude(permission__resource_id=self.permission.resource_id).exists():
                raise ValidationError({"permission": "已有字段策略与目标动作不属于同一资源。"})
            if self.role_id and not self.role.is_protected and self.fields.filter(permission__is_sensitive=True).filter(
                Q(read_state="PLAIN") | Q(can_write=True)
            ).exists():
                raise ValidationError({"role": "包含敏感字段能力的授权不能转交普通角色。"})


class GrantDepartment(TimestampedModel):
    """保存一份 CUSTOM 授权的精确部门集合，不自动包含下级。"""

    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="departments")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["grant", "department"], name="rbac_grant_dept_unique")]

    def clean(self):
        """指定部门不能挂到其他范围类型，空明细的执行语义仍为无授权范围。"""
        super().clean()
        if self.grant_id and self.grant.scope != Grant.Scope.CUSTOM:
            raise ValidationError({"grant": "只有 CUSTOM 授权可配置指定部门。"})


class GrantField(TimestampedModel):
    """一份授权的字段读写策略，缺省隐藏且不可写。"""

    class ReadState(models.TextChoices):
        PLAIN = "PLAIN", "明文"
        MASKED = "MASKED", "脱敏"
        HIDDEN = "HIDDEN", "隐藏"

    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="fields")
    permission = models.ForeignKey(Permission, on_delete=models.PROTECT)
    read_state = models.CharField(max_length=16, choices=ReadState.choices, default=ReadState.HIDDEN)
    # 读取展示状态与写入权限分开存储；策略引擎仍需在请求时执行授权检查。
    can_write = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["grant", "permission"], name="rbac_grant_field_unique"),
            models.CheckConstraint(condition=Q(read_state__in=["PLAIN", "MASKED", "HIDDEN"]), name="rbac_field_state_valid"),
        ]

    def clean(self):
        """校验同资源及敏感能力边界，不将可读明文解释为可以写入。"""
        super().clean()
        if self.permission_id and self.permission.kind != Permission.Kind.FIELD:
            raise ValidationError({"permission": "字段策略只能关联 FIELD。"})
        if self.permission_id and self.grant_id and self.permission.resource_id != self.grant.permission.resource_id:
            raise ValidationError({"permission": "字段与动作必须属于同一资源。"})
        if self.permission_id and self.grant_id and self.permission.is_sensitive:
            if not self.grant.role.is_protected and (self.read_state == self.ReadState.PLAIN or self.can_write):
                raise ValidationError({"grant": "普通角色不能获得敏感字段的明文读取或写入能力。"})


class RoleDelegation(TimestampedModel):
    """声明普通角色可被谁分配或维护元信息，不授予修改授权内容的权利。"""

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
        """受保护角色不进入普通委派；服务还需检查发起人及目标账号。"""
        super().clean()
        if self.target_role_id and self.target_role.is_protected:
            raise ValidationError({"target_role": "受保护角色不可委派给普通角色管理。"})
