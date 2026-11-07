"""隔离 MySQL 中验证声明发布、撤销门禁、事务审计与并发锁定。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import StringIO
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import DatabaseError, OperationalError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature

from apps.core.models import User
from apps.infra.models import AuditLog
from apps.rbac.models import Grant, GrantField, Module, Permission, Resource, Role
from apps.rbac.services.catalog import require_enabled_resource, set_module_enabled, synchronize_catalog
from apps.rbac.services.control import ControlUnavailable, control_transaction
from apps.rbac.services.declarations import ActionSpec, CatalogConflict, FieldClass, FieldSpec, MenuSpec, build_catalog
from apps.rbac.tests.catalog_fixtures import DEMO, RECORD


class CatalogSyncTests(TestCase):
    """证明同步只维护目录，既有授权不会被覆盖或自动扩大。"""

    def setUp(self):
        self.catalog = build_catalog((DEMO,))

    def test_first_sync_creates_disabled_catalog_without_roles_or_grants(self):
        result = synchronize_catalog(self.catalog)
        self.assertEqual(result.created, 8)
        self.assertFalse(Module.objects.get(code="demo").enabled)
        self.assertFalse(Module.objects.get(code="platform").enabled)
        self.assertFalse(Role.objects.exists())
        self.assertFalse(Grant.objects.exists())
        self.assertEqual(Resource.objects.get(code="demo.record").definition, RECORD.definition())
        self.assertEqual(AuditLog.objects.get().action, "catalog.sync")

    def test_second_module_is_connected_by_declaration_without_platform_changes(self):
        synchronize_catalog(self.catalog)
        other = replace(DEMO, code="other", resources=(replace(RECORD, ownership_key="other.record.v1"),))
        catalog = build_catalog((DEMO, other))
        result = synchronize_catalog(catalog)
        self.assertEqual(result.created, 8)
        self.assertTrue(Resource.objects.filter(code="other.record").exists())
        self.assertFalse(Module.objects.get(code="other").enabled)
        self.assertFalse(Grant.objects.exists())

    def test_repeat_sync_preserves_ids_timestamps_and_enabled_state(self):
        synchronize_catalog(self.catalog)
        Module.objects.filter(code="demo").update(enabled=True)
        before = list(Permission.objects.order_by("pk").values_list("pk", "updated_at"))
        result = synchronize_catalog(self.catalog)
        self.assertEqual((result.created, result.updated, result.unchanged), (0, 0, 8))
        self.assertEqual(before, list(Permission.objects.order_by("pk").values_list("pk", "updated_at")))
        self.assertTrue(Module.objects.get(code="demo").enabled)

    def test_only_controlled_or_writable_fields_generate_permissions(self):
        resource = replace(RECORD, fields=RECORD.fields + (FieldSpec("title", "标题", FieldClass.PUBLIC, writable=True),))
        synchronize_catalog(build_catalog((replace(DEMO, resources=(resource,)),)))
        self.assertFalse(Permission.objects.filter(code="demo.record.field.id").exists())
        self.assertFalse(Permission.objects.filter(code="demo.record.field.internal_note").exists())
        self.assertTrue(Permission.objects.filter(code="demo.record.field.title").exists())

    def test_new_permissions_and_display_name_updates_preserve_existing_grant(self):
        synchronize_catalog(self.catalog)
        role = Role.objects.create(code="reviewer", name="审阅角色")
        grant = Grant.objects.create(role=role, permission=Permission.objects.get(code="demo.record.action.view"), scope=Grant.Scope.DEPT)
        policy = GrantField.objects.create(grant=grant, permission=Permission.objects.get(code="demo.record.field.amount"))
        resource = replace(RECORD, name="新显示名称", actions=RECORD.actions + (ActionSpec("download", "下载"),))
        synchronize_catalog(build_catalog((replace(DEMO, name="新名称", resources=(resource,)),)))
        grant.refresh_from_db()
        policy.refresh_from_db()
        self.assertEqual(grant.scope, Grant.Scope.DEPT)
        self.assertEqual(policy.read_state, GrantField.ReadState.HIDDEN)
        self.assertFalse(Grant.objects.filter(permission__key="download").exists())

    def test_removing_published_module_resource_or_permission_fails_without_deletion(self):
        synchronize_catalog(self.catalog)
        catalogs = (
            build_catalog(()), build_catalog((replace(DEMO, resources=()),)),
            build_catalog((replace(DEMO, resources=(replace(RECORD, actions=RECORD.actions[:1]),)),)),
        )
        for catalog in catalogs:
            with self.subTest(catalog=catalog), self.assertRaises(CatalogConflict):
                synchronize_catalog(catalog)
            self.assertEqual(Permission.objects.count(), 6)
        self.assertEqual(AuditLog.objects.filter(action="catalog.sync.failed").count(), 3)

    def test_semantic_changes_are_rejected_instead_of_reusing_codes(self):
        synchronize_catalog(self.catalog)
        variants = (
            replace(RECORD, ownership_key="changed.v2"),
            replace(RECORD, scopes=frozenset({"ALL"})),
            replace(RECORD, fields=tuple(replace(field, classification=FieldClass.PUBLIC, is_sensitive=False, masker=None) if field.key == "amount" else field for field in RECORD.fields)),
            replace(RECORD, actions=(replace(RECORD.actions[0], is_sensitive=True),) + RECORD.actions[1:]),
        )
        for resource in variants:
            with self.subTest(resource=resource), self.assertRaises(CatalogConflict):
                synchronize_catalog(build_catalog((replace(DEMO, resources=(resource,)),)))
        self.assertEqual(Resource.objects.get().definition, RECORD.definition())

    def test_legacy_resource_with_permissions_requires_explicit_manifest_migration(self):
        synchronize_catalog(self.catalog)
        Resource.objects.update(definition={})
        with self.assertRaises(CatalogConflict):
            synchronize_catalog(self.catalog)

    def test_existing_permission_with_wrong_type_is_not_silently_repaired(self):
        synchronize_catalog(self.catalog)
        Permission.objects.filter(code="demo.record.action.view").update(kind=Permission.Kind.FIELD)
        with self.assertRaises(CatalogConflict):
            synchronize_catalog(self.catalog)

    def test_success_audit_failure_rolls_back_all_catalog_and_control_creation(self):
        with patch("apps.rbac.services.catalog.control_audit.record_catalog_sync", side_effect=DatabaseError("模拟审计不可用")):
            with self.assertRaises(DatabaseError):
                synchronize_catalog(self.catalog)
        self.assertFalse(Module.objects.exists())
        self.assertFalse(Resource.objects.exists())
        self.assertFalse(Permission.objects.exists())
        self.assertEqual(AuditLog.objects.get().action, "catalog.sync.failed")

    def test_parent_menus_can_be_declared_after_children(self):
        menus = (MenuSpec("child", "子菜单", parent="demo.record.menu.root"), MenuSpec("root", "根菜单"))
        catalog = build_catalog((replace(DEMO, resources=(replace(RECORD, menus=menus),)),))
        synchronize_catalog(catalog)
        self.assertEqual(Permission.objects.get(key="child").parent.code, "demo.record.menu.root")

    def test_regular_control_transaction_does_not_bootstrap_missing_lock(self):
        with self.assertRaises(ControlUnavailable), control_transaction():
            self.fail("缺少控制锁时不能进入写事务。")
        self.assertFalse(Module.objects.exists())

    @override_settings(MBOSS_MODULE_DECLARATIONS=("apps.rbac.tests.catalog_fixtures.DEMO",))
    def test_apply_command_uses_only_configured_declarations(self):
        output = StringIO()
        call_command("sync_modules", apply=True, stdout=output)
        self.assertIn("同步完成", output.getvalue())
        self.assertFalse(Module.objects.get(code="demo").enabled)


class ModuleLifecycleTests(TestCase):
    """开关读取当前值，但门禁通过不能替代 BASE-07 的范围和字段授权。"""

    def setUp(self):
        self.catalog = build_catalog((DEMO,))
        synchronize_catalog(self.catalog)
        self.superuser = User.objects.create_superuser("fixture_superuser", "fixture-password", must_change_password=False)
        self.ordinary = User.objects.create_user("fixture_ordinary")

    def test_disabled_unknown_and_unsynchronized_resources_are_denied(self):
        for code in ("demo.record", "demo.unknown", "unknown.record"):
            with self.subTest(code=code), self.assertRaises(PermissionDenied):
                require_enabled_resource(code, catalog=self.catalog)

    def test_toggle_is_observed_on_next_gate_call_and_audited(self):
        set_module_enabled("demo", True, actor=self.superuser, catalog=self.catalog)
        self.assertIs(require_enabled_resource("demo.record", catalog=self.catalog), RECORD)
        set_module_enabled("demo", False, actor=self.superuser, catalog=self.catalog)
        with self.assertRaises(PermissionDenied):
            require_enabled_resource("demo.record", catalog=self.catalog)
        self.assertEqual(AuditLog.objects.filter(action="module.set_enabled").count(), 2)

    def test_ordinary_or_now_disabled_superuser_cannot_change_state(self):
        self.ordinary.is_superuser = True
        User.objects.filter(pk=self.superuser.pk).update(is_active=False)
        for actor in (self.ordinary, self.superuser):
            with self.subTest(actor=actor.pk), self.assertRaises(PermissionDenied):
                set_module_enabled("demo", True, actor=actor, catalog=self.catalog)
        self.assertFalse(Module.objects.get(code="demo").enabled)
        failed = AuditLog.objects.filter(action="module.set_enabled.failed")
        self.assertEqual(set(failed.values_list("actor_id", flat=True)), {self.ordinary.pk, self.superuser.pk})
        self.assertEqual(set(failed.values_list("target_id", flat=True)), {"demo"})

    def test_unpublished_new_definition_is_denied_even_when_module_enabled(self):
        set_module_enabled("demo", True, actor=self.superuser, catalog=self.catalog)
        updated = replace(RECORD, actions=RECORD.actions + (ActionSpec("download", "下载"),))
        catalog = build_catalog((replace(DEMO, resources=(updated,)),))
        with self.assertRaises(PermissionDenied):
            require_enabled_resource("demo.record", catalog=catalog)

    def test_resource_cannot_borrow_enabled_state_from_another_module(self):
        other = Module.objects.create(code="other", name="其他模块", enabled=True)
        Resource.objects.filter(code="demo.record").update(module=other)
        with self.assertRaises(PermissionDenied):
            require_enabled_resource("demo.record", catalog=self.catalog)

    def test_module_state_and_success_audit_commit_together(self):
        with patch("apps.rbac.services.catalog.control_audit.record_module_state", side_effect=DatabaseError("模拟审计故障")):
            with self.assertRaises(DatabaseError):
                set_module_enabled("demo", True, actor=self.superuser, catalog=self.catalog)
        self.assertFalse(Module.objects.get(code="demo").enabled)
        self.assertTrue(AuditLog.objects.filter(action="module.set_enabled.failed").exists())


@skipUnlessDBFeature("has_select_for_update")
class CatalogConcurrencyTests(TransactionTestCase):
    """使用独立 MySQL 连接检验首次发布竞争和真实锁排他性。"""

    def test_catalog_publish_rejects_outer_business_transaction(self):
        with transaction.atomic(), self.assertRaises(RuntimeError):
            synchronize_catalog(build_catalog((DEMO,)))
        self.assertFalse(Module.objects.exists())

    def test_concurrent_first_sync_keeps_one_control_and_one_catalog(self):
        catalog = build_catalog((DEMO,))
        barrier = Barrier(2)

        def publish():
            """每个线程使用自己的数据库连接，结束后立即关闭。"""
            try:
                barrier.wait(timeout=5)
                return synchronize_catalog(catalog)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(publish) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(sorted(result.created for result in results), [0, 8])
        self.assertEqual(Module.objects.filter(code="platform").count(), 1)
        self.assertEqual(Permission.objects.count(), 6)
        self.assertEqual(AuditLog.objects.filter(action="catalog.sync").count(), 2)

    def test_second_connection_cannot_enter_until_control_lock_is_released(self):
        synchronize_catalog(build_catalog((DEMO,)))

        def acquire():
            """限定测试等待一秒，避免锁故障导致测试无限挂起。"""
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                with control_transaction():
                    return "acquired"
            except OperationalError as error:
                return error.args[0]
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with control_transaction():
                self.assertEqual(executor.submit(acquire).result(timeout=5), 1205)
            self.assertEqual(executor.submit(acquire).result(timeout=5), "acquired")
