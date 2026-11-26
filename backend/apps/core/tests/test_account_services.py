"""受保护账号管理、维护命令和最后超级账号的并发验收。"""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings

from apps.core.models import User
from apps.core.services import accounts
from apps.core.tests.test_authentication import FAST_HASHERS, NEW_PASSWORD, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog
from apps.rbac.models import Grant, Role
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import build_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class AccountControlTests(TestCase):
    """只允许已改密超级账号维护，普通元信息入口不能携带保护字段。"""

    def setUp(self):
        synchronize_catalog(build_catalog(()))
        self.root = User.objects.create_superuser("fixture_root", PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user("fixture_staff", PASSWORD, must_change_password=False)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, username=self.root.username)

    def test_create_is_ordinary_forced_change_without_roles(self):
        response = submit(self.client, "/api/core/accounts/", {"username": "fixture_created", "password": PASSWORD})
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="fixture_created")
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.must_change_password)
        self.assertFalse(user.roles.exists())
        self.assertNotIn("password", response.json())
        self.assertNotIn("auth_version", response.json())

    def test_mobile_signup_rename_and_legacy_login(self):
        """手机是唯一登录名，换号撤销原会话，旧用户名账号仍通过同一入口。"""
        number, next_number = "13900000021", "13900000022"
        response = submit(self.client, "/api/core/accounts/", {"login_kind": "MOBILE", "username": number, "password": PASSWORD})
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(pk=response.json()["id"])
        self.assertEqual((user.username, user.login_kind), (number, User.LoginKind.MOBILE))
        self.assertFalse(user.is_superuser or user.roles.exists())
        member = Client(enforce_csrf_checks=True)
        self.assertTrue(sign_in(member, number).json()["must_change_password"])
        self.assertEqual(submit(member, "/api/core/auth/password/", {"old_password": PASSWORD, "password": NEW_PASSWORD}).status_code, 200)
        self.assertEqual(member.get("/api/core/accounts/").status_code, 403)
        self.assertFalse(AuditLog.objects.filter(actor=user, actor_label__contains=number).exists())
        self.assertTrue(AuditLog.objects.filter(actor=user, actor_label=f"账号 #{user.pk}").exists())
        detail = f"/api/core/accounts/{user.pk}/"
        self.assertEqual(submit(self.client, detail, {"username": "普通文字"}, method="patch").status_code, 400)
        self.assertEqual(submit(self.client, detail, {"login_kind": "NAMED"}, method="patch").status_code, 400)
        self.assertEqual(submit(self.client, detail, {"username": next_number}, method="patch").status_code, 200)
        self.assertEqual(member.get("/api/core/auth/me/").status_code, 401)
        self.assertEqual(sign_in(member, number, NEW_PASSWORD).status_code, 401)
        self.assertEqual(sign_in(member, next_number, NEW_PASSWORD).status_code, 200)
        self.assertEqual(sign_in(Client(enforce_csrf_checks=True), self.staff.username).status_code, 200)

    def test_mobile_and_named_identifiers_share_the_existing_unique_namespace(self):
        """已有数字用户名同样占用标识，非法手机号、类型和重复号码均不得开户。"""
        path = "/api/core/accounts/"
        number = "13800000021"
        existing = User.objects.create_user(number, PASSWORD, must_change_password=False)
        for name, kind in [(number, "MOBILE"), ("12800000000", "MOBILE"), ("employee", "MOBILE"),
                           ("1380000002", "MOBILE"), ("13800000021", "OTHER")]:
            with self.subTest(name=name, kind=kind):
                response = submit(self.client, path, {"username": name, "password": PASSWORD, "login_kind": kind})
                self.assertEqual(response.status_code, 400)
        existing.refresh_from_db()
        self.assertEqual(existing.login_kind, User.LoginKind.NAMED)
        self.assertEqual(existing.auth_version, 1)
        self.assertFalse(existing.must_change_password)
        self.assertEqual(sign_in(Client(enforce_csrf_checks=True), number).status_code, 200)

    def test_account_search_prioritizes_the_exact_login_across_pages(self):
        """刚建账号优先于旧显示名部分匹配，普通员工不可读取控制面搜索。"""
        root = "/api/core/accounts/search/?page=1&page_size=1"
        name = "13900000024"
        self.staff.display_name = "历史备注 " + name
        self.staff.save(update_fields=["display_name"])
        person = User.objects.create_user(name, PASSWORD, login_kind=User.LoginKind.MOBILE)
        response = submit(self.client, root, {"query": name})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(response.json()["results"][0]["id"], person.pk)
        self.assertNotIn(name, response.json()["next"])
        self.assertEqual(submit(self.client, root, {"query": "历史备注"}).json()["results"][0]["id"], self.staff.pk)
        self.assertEqual(submit(self.client, root, {"query": " "}).status_code, 400)
        ordinary = Client(enforce_csrf_checks=True)
        sign_in(ordinary)
        self.assertEqual(submit(ordinary, root, {"query": name}).status_code, 403)

    def test_create_and_update_reject_protected_field_injection(self):
        response = submit(self.client, "/api/core/accounts/", {"username": "fixture_bad", "password": PASSWORD, "is_superuser": True})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="fixture_bad").exists())
        for changes in ({"roles": [1]}, {"auth_version": 20}, {"is_superuser": True}):
            with self.subTest(changes=changes):
                response = submit(self.client, f"/api/core/accounts/{self.staff.pk}/", changes, method="patch")
                self.assertEqual(response.status_code, 400)

    def test_ordinary_actor_cannot_reset_protected_account(self):
        role = Role.objects.create(code="fixture_protected", name="受保护角色")
        self.root.roles.add(role)
        client = Client(enforce_csrf_checks=True)
        sign_in(client)
        response = submit(client, f"/api/core/accounts/{self.root.pk}/password/", {"password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 403)
        with self.assertRaises(PermissionDenied):
            accounts.reset_password(actor=self.staff, target_id=self.root.pk, password=NEW_PASSWORD)

    def test_last_superuser_cannot_be_deactivated_or_demoted(self):
        for operation in (
            lambda: accounts.update_account(actor=self.root, target_id=self.root.pk, changes={"is_active": False}),
            lambda: accounts.set_superuser(actor=self.root, target_id=self.root.pk, enabled=False),
        ):
            with self.assertRaises(ValidationError):
                operation()
        self.root.refresh_from_db()
        self.assertTrue(self.root.is_active and self.root.is_superuser)

    def test_superuser_grant_is_explicit_and_invalidates_previous_identity(self):
        version = self.staff.auth_version
        accounts.set_superuser(actor=self.root, target_id=self.staff.pk, enabled=True)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_superuser)
        self.assertEqual(self.staff.auth_version, version + 1)
        self.assertFalse(Grant.objects.exists())

    def test_stale_request_version_cannot_make_control_change(self):
        fresh = User.objects.get(pk=self.root.pk)
        fresh.auth_version += 1
        fresh.save()
        with self.assertRaises(PermissionDenied):
            accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"display_name": "拒绝"})

    def test_audit_failure_rolls_back_account_creation(self):
        with patch("apps.core.services.accounts.record_identity", side_effect=DatabaseError("测试审计故障")):
            response = submit(self.client, "/api/core/accounts/", {"username": "fixture_rollback", "password": PASSWORD})
        self.assertEqual(response.status_code, 503)
        self.assertFalse(User.objects.filter(username="fixture_rollback").exists())
        self.assertTrue(AuditLog.objects.filter(action="account.create.failed").exists())

    def test_physical_delete_and_public_registration_are_not_exposed(self):
        self.assertEqual(submit(self.client, f"/api/core/accounts/{self.staff.pk}/", {}, method="delete").status_code, 405)
        self.assertEqual(self.client.post("/api/core/auth/register/", {}).status_code, 404)
        self.assertTrue(User.objects.filter(pk=self.staff.pk).exists())


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MaintenanceIdentityTests(TestCase):
    """初始化/恢复是明确的可信维护入口，不能自动提升普通账号。"""

    def setUp(self):
        synchronize_catalog(build_catalog(()))

    def test_initialize_once_then_require_password_change(self):
        user = accounts.initialize_admin(username="fixture_first", password=PASSWORD)
        self.assertTrue(user.is_active and user.is_superuser and user.must_change_password)
        with self.assertRaises(ValidationError):
            accounts.initialize_admin(username="fixture_second", password=PASSWORD)

    def test_recovery_only_resets_existing_superuser_and_bumps_epoch(self):
        ordinary = User.objects.create_user("fixture_ordinary", PASSWORD)
        with self.assertRaises(ValidationError):
            accounts.initialize_admin(username=ordinary.username, password=NEW_PASSWORD, recover=True)
        user = accounts.initialize_admin(username="fixture_first", password=PASSWORD)
        previous = user.auth_version
        recovered = accounts.initialize_admin(username=user.username, password=NEW_PASSWORD, recover=True)
        self.assertEqual(recovered.auth_version, previous + 1)
        self.assertTrue(recovered.check_password(NEW_PASSWORD))
        self.assertTrue(recovered.must_change_password)

    def test_default_framework_credential_commands_are_overridden(self):
        for name in ("createsuperuser", "changepassword"):
            self.assertEqual(get_commands()[name], "apps.core")
            with self.assertRaises(CommandError):
                call_command(name)

    def test_interactive_command_does_not_print_password(self):
        output = StringIO()
        with patch("apps.core.management.commands.bootstrap_admin.sys.stdin.isatty", return_value=True), patch(
            "apps.core.management.commands.bootstrap_admin.getpass", side_effect=[PASSWORD, PASSWORD]
        ):
            call_command("bootstrap_admin", username="fixture_interactive", stdout=output)
        self.assertNotIn(PASSWORD, output.getvalue())
        self.assertTrue(User.objects.filter(username="fixture_interactive", must_change_password=True).exists())

    def test_noninteractive_command_cannot_fall_back_to_visible_password(self):
        with patch("apps.core.management.commands.bootstrap_admin.sys.stdin.isatty", return_value=False), patch(
            "apps.core.management.commands.bootstrap_admin.getpass"
        ) as prompt:
            with self.assertRaises(CommandError):
                call_command("bootstrap_admin", username="fixture_not_created")
        prompt.assert_not_called()
        self.assertFalse(User.objects.exists())


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class LoginKindMigrationTests(TransactionTestCase):
    """真实升级前后的用户名、身份、密码、角色和已签发会话保持可用。"""

    def test_upgrading_preserves_a_signed_in_named_account(self):
        synchronize_catalog(build_catalog(()))
        account = User.objects.create_user("fixture_migration", PASSWORD, must_change_password=False, auth_version=7)
        role = Role.objects.create(code="fixture_legacy_role", name="原角色")
        account.roles.add(role)
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(browser, account.username).status_code, 200)
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [("core", "0003_login_bucket")]
        executor.migrate(before)
        historical_user = executor.loader.project_state(before).apps.get_model("core", "User")
        original = historical_user.objects.values("username", "password", "auth_version").get(pk=account.pk)
        MigrationExecutor(connection).migrate(latest)
        account.refresh_from_db()
        self.assertEqual(account.login_kind, User.LoginKind.NAMED)
        self.assertEqual(original, {key: getattr(account, key) for key in original})
        self.assertTrue(account.roles.filter(pk=role.pk).exists())
        self.assertEqual(browser.get("/api/core/auth/me/").json()["username"], account.username)
        self.assertEqual(sign_in(Client(enforce_csrf_checks=True), account.username).status_code, 200)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class AccountConcurrencyTests(TransactionTestCase):
    """独立连接竞争同一控制锁，验证保护规则覆盖检查到提交的时间段。"""

    def setUp(self):
        synchronize_catalog(build_catalog(()))

    def test_two_superusers_cannot_both_disable_themselves(self):
        users = [User.objects.create_superuser(f"fixture_admin_{index}", PASSWORD, must_change_password=False) for index in range(2)]
        barrier = Barrier(2)

        def disable(user):
            try:
                barrier.wait(timeout=5)
                try:
                    accounts.update_account(actor=user, target_id=user.pk, changes={"is_active": False})
                    return True
                except ValidationError:
                    return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(disable, user) for user in users]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(User.objects.filter(is_active=True, is_superuser=True).count(), 1)

    def test_concurrent_bootstrap_only_creates_one_superuser(self):
        barrier = Barrier(2)

        def initialize(index):
            try:
                barrier.wait(timeout=5)
                try:
                    accounts.initialize_admin(username=f"fixture_first_{index}", password=PASSWORD)
                    return True
                except ValidationError:
                    return False
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(initialize, index) for index in range(2)]
            self.assertEqual(sorted(future.result(timeout=15) for future in futures), [False, True])
        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
