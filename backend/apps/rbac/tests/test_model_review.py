"""验证模型评审发现的目录变更、敏感能力及删除影响反例。"""

from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from apps.core.models import User
from apps.rbac.models import (
    Grant, GrantDepartment, GrantField, Module, Permission, Resource,
    Role, RoleDelegation, RoleMenu,
)
from apps.org.models import Department


class AuthorizationModelReviewTests(TestCase):
    """直接验证模型结构边界，不将这些检查冒充策略引擎验收。"""

    @classmethod
    def setUpTestData(cls):
        """使用虚构目录和两类角色，不接触真实账号及薪资数据。"""
        cls.module = Module.objects.create(code="demo", name="测试模块")
        cls.resource = Resource.objects.create(module=cls.module, code="demo.record", name="测试记录")
        cls.other = Resource.objects.create(module=cls.module, code="demo.other", name="其他记录")
        cls.protected = Role.objects.create(code="protected", name="受保护角色")
        cls.ordinary = Role.objects.create(code="ordinary", name="普通角色", is_protected=False)
        cls.view = cls.make_permission(cls.resource, Permission.Kind.ACTION, "view")
        cls.other_view = cls.make_permission(cls.other, Permission.Kind.ACTION, "view")
        cls.secret = cls.make_permission(cls.resource, Permission.Kind.FIELD, "secret", is_sensitive=True)
        cls.menu = cls.make_permission(cls.resource, Permission.Kind.MENU, "list")

    @staticmethod
    def make_permission(resource, kind, key, **values):
        """构造内部一致的测试目录；待测变更另行显式调用 full_clean。"""
        return Permission.objects.create(
            resource=resource, kind=kind, key=key,
            code=f"{resource.code}.{kind.lower()}.{key}", name=key, **values,
        )

    def make_secret_grant(self, read_state=GrantField.ReadState.PLAIN, can_write=False):
        """为受保护角色创建一份敏感字段授权，作为反向变更的检查依据。"""
        grant = Grant.objects.create(role=self.protected, permission=self.view, scope=Grant.Scope.ALL)
        GrantField.objects.create(
            grant=grant, permission=self.secret, read_state=read_state, can_write=can_write,
        )
        return grant

    def test_module_codes_reject_non_contract_identifiers(self):
        """SlugField 默认允许的大小写和连字符不能混入稳定模块编码。"""
        for code in ["Bad", "bad-code", "1demo", "demo\n", "中文"]:
            with self.subTest(code=code), self.assertRaises(ValidationError):
                Module(code=code, name="测试").full_clean()

    def test_resource_codes_reject_extra_segments_and_invalid_names(self):
        """同模块前缀正确仍不足够，还须严格满足两段编码。"""
        for code in ["demo.record.extra", "demo.Record", "demo.bad-name", "demo.1record"]:
            with self.subTest(code=code), self.assertRaises(ValidationError):
                Resource(module=self.module, code=code, name="测试").full_clean()

    def test_permission_key_uses_contract_identifier(self):
        """完整 code 与 key 一致时，也必须拒绝不合法的 key。"""
        permission = Permission(
            resource=self.resource, kind=Permission.Kind.ACTION, key="bad-key",
            code="demo.record.action.bad-key", name="测试",
        )
        with self.assertRaises(ValidationError):
            permission.full_clean()

    def test_valid_underscores_digits_and_chinese_display_names(self):
        """编码可含下划线和数字，中文显示名称不受编码字符规则限制。"""
        module = Module(code="module_2", name="中文模块")
        module.full_clean()
        module.save()
        resource = Resource(module=module, code="module_2.record_2", name="中文资源")
        resource.full_clean()
        resource.save()
        Permission(
            resource=resource, kind=Permission.Kind.ACTION, key="view_2",
            code="module_2.record_2.action.view_2", name="中文动作",
        ).full_clean()

    def test_used_action_cannot_be_retyped(self):
        """目录改类型不能让既有 Grant 变成字段授权。"""
        Grant.objects.create(role=self.protected, permission=self.view, scope=Grant.Scope.ALL)
        self.view.kind = Permission.Kind.FIELD
        self.view.code = "demo.record.field.view"
        with self.assertRaises(ValidationError):
            self.view.full_clean()

    def test_used_field_cannot_be_retyped(self):
        self.make_secret_grant()
        self.secret.kind = Permission.Kind.ACTION
        self.secret.code = "demo.record.action.secret"
        with self.assertRaises(ValidationError):
            self.secret.full_clean()

    def test_used_menu_cannot_be_retyped(self):
        RoleMenu.objects.create(role=self.protected, permission=self.menu)
        self.menu.kind = Permission.Kind.ACTION
        self.menu.code = "demo.record.action.list"
        with self.assertRaises(ValidationError):
            self.menu.full_clean()

    def test_parent_menu_cannot_become_action(self):
        child = self.make_permission(self.resource, Permission.Kind.MENU, "detail")
        child.parent = self.menu
        child.save()
        self.menu.kind = Permission.Kind.ACTION
        self.menu.code = "demo.record.action.list"
        with self.assertRaises(ValidationError):
            self.menu.full_clean()

    def test_used_field_cannot_move_to_another_resource(self):
        self.make_secret_grant()
        self.secret.resource = self.other
        self.secret.code = "demo.other.field.secret"
        with self.assertRaises(ValidationError):
            self.secret.full_clean()

    def test_used_action_cannot_move_away_from_its_fields(self):
        self.make_secret_grant()
        self.view.resource = self.other
        self.view.code = "demo.other.action.view"
        with self.assertRaises(ValidationError):
            self.view.full_clean()

    def test_grant_action_change_preserves_field_resource(self):
        grant = self.make_secret_grant()
        grant.permission = self.other_view
        with self.assertRaises(ValidationError):
            grant.full_clean()

    def test_custom_scope_cannot_leave_department_details(self):
        department = Department.objects.create(code="ops", name="测试部门")
        grant = Grant.objects.create(role=self.protected, permission=self.view, scope=Grant.Scope.CUSTOM)
        GrantDepartment.objects.create(grant=grant, department=department)
        grant.scope = Grant.Scope.ALL
        with self.assertRaises(ValidationError):
            grant.full_clean()

    def test_empty_custom_scope_is_a_valid_empty_definition(self):
        """空明细可保存定义；运行时必须为空范围，而不是自动变成 ALL。"""
        Grant(role=self.ordinary, permission=self.view, scope=Grant.Scope.CUSTOM).full_clean()

    def test_ordinary_role_cannot_receive_sensitive_action(self):
        action = self.make_permission(self.resource, Permission.Kind.ACTION, "sensitive", is_sensitive=True)
        with self.assertRaises(ValidationError):
            Grant(role=self.ordinary, permission=action, scope=Grant.Scope.ALL).full_clean()

    def test_ordinary_role_cannot_read_sensitive_field_plaintext(self):
        grant = Grant.objects.create(role=self.ordinary, permission=self.view, scope=Grant.Scope.ALL)
        with self.assertRaises(ValidationError):
            GrantField(grant=grant, permission=self.secret, read_state=GrantField.ReadState.PLAIN).full_clean()

    def test_ordinary_role_cannot_write_hidden_sensitive_field(self):
        """隐藏字段与写入能力独立；不能靠隐藏读取态绕过敏感写入限制。"""
        grant = Grant.objects.create(role=self.ordinary, permission=self.view, scope=Grant.Scope.ALL)
        with self.assertRaises(ValidationError):
            GrantField(grant=grant, permission=self.secret, can_write=True).full_clean()

    def test_ordinary_role_may_have_masked_nonwritable_field_definition(self):
        grant = Grant.objects.create(role=self.ordinary, permission=self.view, scope=Grant.Scope.ALL)
        GrantField(
            grant=grant, permission=self.secret, read_state=GrantField.ReadState.MASKED,
        ).full_clean()

    def test_role_with_sensitive_field_cannot_be_downgraded(self):
        self.make_secret_grant()
        self.protected.is_protected = False
        with self.assertRaises(ValidationError):
            self.protected.full_clean()

    def test_grant_with_sensitive_field_cannot_move_to_ordinary_role(self):
        grant = self.make_secret_grant()
        grant.role = self.ordinary
        with self.assertRaises(ValidationError):
            grant.full_clean()

    def test_ordinary_action_cannot_be_marked_sensitive_with_existing_grants(self):
        Grant.objects.create(role=self.ordinary, permission=self.view, scope=Grant.Scope.ALL)
        self.view.is_sensitive = True
        with self.assertRaises(ValidationError):
            self.view.full_clean()

    def test_field_sensitivity_upgrade_checks_existing_plaintext_grants(self):
        field = self.make_permission(self.resource, Permission.Kind.FIELD, "public_amount")
        grant = Grant.objects.create(role=self.ordinary, permission=self.view, scope=Grant.Scope.ALL)
        GrantField.objects.create(grant=grant, permission=field, read_state=GrantField.ReadState.PLAIN)
        field.is_sensitive = True
        with self.assertRaises(ValidationError):
            field.full_clean()

    def test_delegated_role_cannot_be_marked_protected(self):
        RoleDelegation.objects.create(manager_role=self.protected, target_role=self.ordinary, can_assign=True)
        self.ordinary.is_protected = True
        with self.assertRaises(ValidationError):
            self.ordinary.full_clean()

    def test_referenced_resource_and_role_are_protected_from_deletion(self):
        """实测 PROTECT，避免把目录删除策略只停留在字段声明上。"""
        with self.assertRaises(ProtectedError):
            self.resource.delete()
        user = User.objects.create_user(username="review_user")
        user.roles.add(self.protected)
        with self.assertRaises(ProtectedError):
            self.protected.delete()

    def test_deleting_grant_cascades_only_its_detail_rows(self):
        grant = self.make_secret_grant()
        grant_id = grant.pk
        grant.delete()
        self.assertFalse(GrantField.objects.filter(grant_id=grant_id).exists())
        self.assertTrue(Permission.objects.filter(pk=self.secret.pk).exists())
