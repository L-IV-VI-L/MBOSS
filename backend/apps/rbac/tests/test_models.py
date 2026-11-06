from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from apps.org.models import Department
from apps.rbac.models import Grant, GrantDepartment, GrantField, Module, Permission, Resource, Role, RoleDelegation, RoleMenu


class AuthorizationModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.module = Module.objects.create(code="demo", name="Demo")
        cls.resource = Resource.objects.create(module=cls.module, code="demo.record", name="Record")
        cls.other = Resource.objects.create(module=cls.module, code="demo.other", name="Other")
        cls.role = Role.objects.create(code="viewer", name="Viewer")
        cls.view = cls.permission(cls.resource, Permission.Kind.ACTION, "view")
        cls.update = cls.permission(cls.resource, Permission.Kind.ACTION, "update")
        cls.field = cls.permission(cls.resource, Permission.Kind.FIELD, "salary")

    @staticmethod
    def permission(resource, kind, key):
        return Permission.objects.create(resource=resource, kind=kind, key=key,
            code=f"{resource.code}.{kind.lower()}.{key}", name=key)

    def test_action_ranges_and_field_strategies_remain_separate(self):
        global_view = Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)
        local_update = Grant.objects.create(role=self.role, permission=self.update, scope=Grant.Scope.DEPT)
        GrantField.objects.create(grant=global_view, permission=self.field)
        GrantField.objects.create(grant=local_update, permission=self.field, can_write=True)
        self.assertFalse(global_view.fields.get().can_write)
        self.assertTrue(local_update.fields.get().can_write)
        self.assertEqual(global_view.fields.get().read_state, GrantField.ReadState.HIDDEN)

    def test_same_action_can_have_distinct_global_and_local_field_states(self):
        global_view = Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)
        local_view = Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.DEPT)
        GrantField.objects.create(grant=global_view, permission=self.field)
        GrantField.objects.create(grant=local_view, permission=self.field, read_state=GrantField.ReadState.PLAIN)
        self.assertEqual(Grant.objects.filter(role=self.role, permission=self.view).count(), 2)

    def test_duplicate_grant_is_rejected_by_database(self):
        Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)

    def test_invalid_scope_is_rejected_by_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Grant.objects.create(role=self.role, permission=self.view, scope="PROJECT")

    def test_field_cannot_be_granted_as_action(self):
        with self.assertRaises(ValidationError):
            Grant(role=self.role, permission=self.field, scope=Grant.Scope.ALL).full_clean()

    def test_action_cannot_be_granted_as_menu(self):
        with self.assertRaises(ValidationError):
            RoleMenu(role=self.role, permission=self.view).full_clean()

    def test_cross_resource_field_is_rejected(self):
        grant = Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)
        other_field = self.permission(self.other, Permission.Kind.FIELD, "salary")
        with self.assertRaises(ValidationError):
            GrantField(grant=grant, permission=other_field).full_clean()

    def test_custom_departments_require_custom_scope(self):
        grant = Grant.objects.create(role=self.role, permission=self.view, scope=Grant.Scope.ALL)
        department = Department.objects.create(code="ops", name="Operations")
        with self.assertRaises(ValidationError):
            GrantDepartment(grant=grant, department=department).full_clean()

    def test_protected_role_cannot_be_delegated(self):
        manager = Role.objects.create(code="platform", name="Platform")
        with self.assertRaises(ValidationError):
            RoleDelegation(manager_role=manager, target_role=self.role, can_assign=True).full_clean()

    def test_unprotected_role_can_be_delegated_explicitly(self):
        manager = Role.objects.create(code="platform", name="Platform")
        self.role.is_protected = False
        self.role.save(update_fields=["is_protected"])
        delegation = RoleDelegation(manager_role=manager, target_role=self.role, can_assign=True)
        delegation.full_clean()
        delegation.save()
        self.assertFalse(delegation.can_edit)

    def test_default_module_is_disabled_and_role_is_protected(self):
        self.assertFalse(self.module.enabled)
        self.assertTrue(self.role.is_protected)

    def test_resource_prefix_and_permission_code_are_validated(self):
        with self.assertRaises(ValidationError):
            Resource(module=self.module, code="wrong.record", name="Wrong").full_clean()
        with self.assertRaises(ValidationError):
            Permission(resource=self.resource, kind=Permission.Kind.ACTION, key="export", code="wrong", name="Wrong").full_clean()
