"""受保护工作台角色、账号授权和菜单撤销的隔离回归。"""

from dataclasses import replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.services.accounts import initialize_admin, set_superuser, update_account
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog
from apps.rbac.models import Module, Role
from apps.rbac.services.authorization import assign_role, create_role, replace_authorizations, set_role_protection
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.declarations import ActionSpec, Ownership
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog
from apps.rbac.services.workbench import ROLE_CODE
from apps.rbac.tests.catalog_fixtures import DEMO, RECORD


def business_module(code):
    """三个测试资源模拟相同的读写合同，使用独立的模块菜单编码。"""
    record = replace(RECORD, actions=RECORD.actions + (ActionSpec("create", "创建", allows_write=True),),
                     menus=(replace(RECORD.menus[0], path=f"/{code}/records"),))
    return replace(DEMO, code=code, resources=(record,))


HR = business_module("hr")
PM = business_module("pm")
FINANCE = business_module("finance")
PATH = "apps.rbac.tests.test_workbench"


@override_settings(PASSWORD_HASHERS=FAST_HASHERS, MBOSS_MODULE_DECLARATIONS=tuple(
    f"{PATH}.{name}" for name in ("HR", "PM", "FINANCE")
) + ("apps.infra.declaration.MODULE",))
class WorkbenchTests(TestCase):
    def setUp(self):
        self.catalog = get_catalog()
        self.root = User.objects.create_superuser("root", PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user("staff", PASSWORD, must_change_password=False)
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.role = Role.objects.get(code=ROLE_CODE)

    def test_publish_reconciles_only_reviewed_resources_and_honors_disablement(self):
        self.assertEqual(set(self.role.users.all()), {self.root})
        context = for_user(self.root)
        self.assertEqual({row["path"] for row in context.menus()},
                         {"/hr/records", "/pm/records", "/finance/records", "/audit"})
        self.assertEqual(context.create_capabilities("hr.record", ("department_id", "internal_note")),
                         {"can_create": True, "create_fields": ["department_id"]})
        self.assertEqual(context.object_write_fields("hr.record", "update", Ownership(), ("department_id", "amount")),
                         ["department_id"])
        with self.assertRaises(PermissionDenied):
            for_user(self.staff).object_write_fields("hr.record", "update", Ownership(), ("department_id",))
        self.assertEqual(for_user(self.staff).create_capabilities("hr.record", ("department_id",)),
                         {"can_create": False, "create_fields": []})
        before = list(self.role.grants.order_by("pk").values_list("pk", flat=True))
        set_module_enabled("finance", False, actor=self.root, catalog=self.catalog)
        synchronize_catalog(self.catalog)
        self.assertEqual(before, list(self.role.grants.order_by("pk").values_list("pk", flat=True)))
        self.assertFalse(Module.objects.get(code="finance").enabled)
        with self.assertRaises(PermissionDenied):
            context.require_action("finance.record", "view")
        with self.assertRaises(PermissionDenied):
            context.require_action("infra.file", "view")

    def test_role_lifecycle_preserves_independent_memberships_and_last_admin(self):
        manual = create_role(actor=self.root, catalog=self.catalog, code="staff_hr", name="HR")
        assign_role(actor=self.root, catalog=self.catalog, role_id=manual.pk, user_id=self.staff.pk)
        with self.assertRaises(ValidationError):
            set_superuser(actor=self.root, target_id=self.root.pk, enabled=False)
        for active in (True, False, True):
            if not self.staff.is_superuser:
                self.staff = set_superuser(actor=self.root, target_id=self.staff.pk, enabled=True)
            self.staff = update_account(actor=self.root, target_id=self.staff.pk, changes={"is_active": active})
            self.assertEqual(self.staff.roles.filter(pk=self.role.pk).exists(), active)
        set_superuser(actor=self.root, target_id=self.staff.pk, enabled=False)
        self.assertEqual(set(self.staff.roles.all()), {manual})
        update_account(actor=self.root, target_id=self.root.pk, changes={"display_name": "新显示名"})
        recovered = initialize_admin(username=self.root.username, password=PASSWORD, recover=True)
        self.assertTrue(recovered.roles.filter(pk=self.role.pk).exists())
        with self.assertRaises(PermissionDenied):
            for_user(recovered).menus()

    def test_managed_role_is_reserved_at_every_assignment_and_grant_entry(self):
        for attempt in (
            lambda: assign_role(actor=self.root, catalog=self.catalog, role_id=self.role.pk, user_id=self.staff.pk),
            lambda: replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.role.pk, grants=()),
            lambda: set_role_protection(actor=self.root, catalog=self.catalog, role_id=self.role.pk, protected=False),
            lambda: create_role(actor=self.root, catalog=self.catalog, code=ROLE_CODE.upper(), name="重复"),
        ):
            with self.assertRaises(PermissionDenied):
                attempt()
        self.assertFalse(self.staff.roles.exists())

    def test_controlled_assignment_is_atomic_and_preserves_managed_members(self):
        api = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(api, username="root").status_code, 200)
        path = f"/api/rbac/accounts/{self.root.pk}/roles/"
        ordinary = Role.objects.create(code="reviewer", name="核对", is_protected=False)
        response = api.get(path)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["role_ids"], [])
        system = next(row for row in payload["roles"] if row["managed"])
        self.assertTrue(system["assigned"])
        self.assertEqual(system["modules"], ["finance", "hr", "infra", "pm"])
        def put(ids, previous):
            return submit(api, path, {"role_ids": ids, "expected_role_ids": previous}, method="put")
        self.assertEqual(put([ordinary.id], []).status_code, 204)
        self.assertEqual(put([], []).status_code, 400)
        self.assertEqual(put([self.role.id], [ordinary.id]).status_code, 400)
        self.assertEqual(set(self.root.roles.all()), {ordinary, self.role})
        self.assertTrue(AuditLog.objects.filter(action="role.assign", detail__added=[ordinary.pk]).exists())
        other = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(other, username="staff").status_code, 200)
        self.assertEqual(other.get(path).status_code, 403)
        self.assertEqual(submit(other, path, {"role_ids": [], "expected_role_ids": [ordinary.id]},
                                method="put").status_code, 403)
