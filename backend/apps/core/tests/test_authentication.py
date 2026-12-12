"""通过真实 Cookie/CSRF 链验证身份签发和撤销，不用 force_login 绕过版本检查。"""

import json
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.models import Session
from django.contrib.sessions.backends.base import UpdateError
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from apps.core.middleware import SESSION_DEADLINE, SESSION_VERSION
from apps.core.models import LoginBucket, User
from apps.core.services import accounts
from apps.infra.models import AuditLog
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import build_catalog


# 仅用于隔离测试的虚构凭证，不是部署密码；测试哈希加速不影响运行配置。
PASSWORD = "Orbit!7jKp93qL"
NEW_PASSWORD = "River!8zFx16pN"
FAST_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
PREFIX = "/api/core/auth/"


def submit(client, path, data, *, method="post"):
    """每次取当前 CSRF token，覆盖登录轮换后的防护链。"""
    token = client.get(PREFIX + "csrf/").json()["csrf_token"]
    return getattr(client, method)(path, data=json.dumps(data), content_type="application/json", HTTP_X_CSRFTOKEN=token)


def sign_in(client, username="fixture_staff", password=PASSWORD):
    """通过正式登录端点签发数据库会话。"""
    return submit(client, PREFIX + "login/", {"username": username, "password": password})


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class AuthenticationTests(TestCase):
    """认证自助入口只操作当前身份；已登录也不自动获得业务授权。"""

    def setUp(self):
        synchronize_catalog(build_catalog(()))
        self.root = User.objects.create_superuser("fixture_root", PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user("fixture_staff", PASSWORD, must_change_password=False)
        self.client = Client(enforce_csrf_checks=True)

    def test_anonymous_login_requires_csrf(self):
        response = self.client.post(PREFIX + "login/", {"username": self.staff.username, "password": PASSWORD})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Session.objects.exists())

    def test_wrong_and_missing_account_return_same_error(self):
        wrong = sign_in(self.client, password="wrong")
        missing = sign_in(self.client, username="fixture_missing", password="wrong")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json(), missing.json())

    def test_success_response_is_minimal_and_cookies_protected(self):
        response = sign_in(self.client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"id", "username", "display_name", "must_change_password"})
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertTrue(self.client.cookies[settings.SESSION_COOKIE_NAME]["httponly"])
        self.assertEqual(self.client.cookies[settings.SESSION_COOKIE_NAME]["samesite"], "Lax")
        self.assertTrue(self.client.cookies[settings.CSRF_COOKIE_NAME]["httponly"])

    def test_logout_revokes_current_cookie_but_preserves_another_session(self):
        other = Client(enforce_csrf_checks=True)
        sign_in(self.client)
        sign_in(other)
        old_cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(submit(self.client, PREFIX + "logout/", {}).status_code, 204)
        self.client.cookies[settings.SESSION_COOKIE_NAME] = old_cookie
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)
        self.assertEqual(other.get(PREFIX + "me/").status_code, 200)

    def test_authenticated_unsafe_request_still_requires_csrf(self):
        sign_in(self.client)
        response = self.client.post(PREFIX + "logout/", data="{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 200)

    def test_absolute_deadline_and_missing_version_reject_sessions(self):
        for key, value in ((SESSION_DEADLINE, 1), (SESSION_VERSION, None)):
            with self.subTest(key=key):
                sign_in(self.client)
                session = self.client.session
                session[key] = value
                session.save()
                self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_expired_database_session_is_rejected(self):
        sign_in(self.client)
        Session.objects.update(expire_date=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_disable_then_enable_does_not_revive_old_cookie(self):
        sign_in(self.client)
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"is_active": False})
        accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"is_active": True})
        self.client.cookies[settings.SESSION_COOKIE_NAME] = cookie
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_password_reset_revokes_old_sessions_and_requires_change(self):
        sign_in(self.client)
        accounts.reset_password(actor=self.root, target_id=self.staff.pk, password=NEW_PASSWORD)
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)
        result = sign_in(self.client, password=NEW_PASSWORD)
        self.assertTrue(result.json()["must_change_password"])

    def test_after_reset_accepts_eight_digits_but_not_seven_or_the_current_password(self):
        """管理员重置后仍须先改密，恰好八位的纯数字新密码可再次登录。"""
        accounts.reset_password(actor=self.root, target_id=self.staff.pk, password=NEW_PASSWORD)
        self.assertTrue(sign_in(self.client, password=NEW_PASSWORD).json()["must_change_password"])
        url = PREFIX + "password/"
        for rejected in ("1" * 7, "🔑" * 4, NEW_PASSWORD):
            response = submit(self.client, url, {"old_password": NEW_PASSWORD, "password": rejected})
            self.assertEqual(response.status_code, 400)
            self.assertTrue(self.client.get(PREFIX + "me/").json()["must_change_password"])
        changed = "1" * 8
        self.assertEqual(submit(self.client, url, {"old_password": NEW_PASSWORD, "password": changed}).status_code, 200)
        fresh = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(fresh, password=NEW_PASSWORD).status_code, 401)
        self.assertFalse(sign_in(fresh, password=changed).json()["must_change_password"])

    def test_only_self_service_uses_the_eight_character_minimum(self):
        """本人改密允许八位纯字母，管理端发放临时凭证仍采用原有强度校验。"""
        sign_in(self.client)
        password = "abcdefgh"
        self.assertEqual(submit(self.client, PREFIX + "password/", {
            "old_password": PASSWORD, "password": password,
        }).status_code, 200)
        admin = Client(enforce_csrf_checks=True)
        sign_in(admin, self.root.username)
        self.assertEqual(submit(admin, "/api/core/accounts/", {
            "username": "temp_policy", "password": password,
        }).status_code, 400)
        self.assertEqual(submit(admin, f"/api/core/accounts/{self.staff.pk}/password/", {
            "password": "x" * 8,
        }).status_code, 400)
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 200)

    def test_self_password_change_rotates_current_session_and_revokes_others(self):
        other = Client(enforce_csrf_checks=True)
        sign_in(self.client)
        sign_in(other)
        old_key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        response = submit(self.client, PREFIX + "password/", {"old_password": PASSWORD, "password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(self.client.cookies[settings.SESSION_COOKIE_NAME].value, old_key)
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 200)
        self.assertEqual(other.get(PREFIX + "me/").status_code, 401)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password(NEW_PASSWORD))

    def test_wrong_old_or_weak_new_password_does_not_change_credentials(self):
        sign_in(self.client)
        before = self.staff.auth_version
        bad = submit(self.client, PREFIX + "password/", {"old_password": "wrong", "password": NEW_PASSWORD})
        self.assertEqual(bad.status_code, 403)
        weak = submit(self.client, PREFIX + "password/", {"old_password": PASSWORD, "password": "123"})
        self.assertEqual(weak.status_code, 400)
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.auth_version, before)
        self.assertTrue(self.staff.check_password(PASSWORD))

    def test_first_login_superuser_can_change_password_but_cannot_manage_accounts(self):
        self.root.must_change_password = True
        self.root.save()
        sign_in(self.client, username=self.root.username)
        self.assertEqual(self.client.get("/api/core/accounts/").status_code, 403)
        response = submit(self.client, PREFIX + "password/", {"old_password": PASSWORD, "password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/core/accounts/").status_code, 200)

    def test_login_audit_failure_cannot_issue_session(self):
        with patch("apps.core.services.sessions.record_identity", side_effect=DatabaseError("测试审计故障")):
            response = sign_in(self.client)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Session.objects.exists())
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_session_save_failure_does_not_get_recreated_by_response_middleware(self):
        with patch("apps.core.services.sessions._stamp_session", side_effect=DatabaseError("测试保存故障")):
            response = sign_in(self.client)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Session.objects.exists())
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_session_backend_update_error_also_clears_pending_identity(self):
        with patch("apps.core.services.sessions._stamp_session", side_effect=UpdateError):
            response = sign_in(self.client)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(Session.objects.exists())

    def test_logout_audit_failure_does_not_report_success_or_remove_old_session(self):
        sign_in(self.client)
        with patch("apps.core.services.sessions.record_identity", side_effect=DatabaseError("测试审计故障")):
            response = submit(self.client, PREFIX + "logout/", {})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 200)

    def test_disabled_account_cannot_login(self):
        accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"is_active": False})
        self.assertEqual(sign_in(self.client).status_code, 401)

    def test_self_change_save_failure_rolls_back_password_and_epoch(self):
        sign_in(self.client)
        with patch("apps.core.services.sessions._stamp_session", side_effect=DatabaseError("测试会话故障")):
            response = submit(self.client, PREFIX + "password/", {"old_password": PASSWORD, "password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 503)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password(PASSWORD))
        self.assertEqual(self.staff.auth_version, 1)

    def test_account_limit_survives_failed_requests_and_case_variants(self):
        for _ in range(5):
            self.assertEqual(sign_in(self.client, password="wrong").status_code, 401)
        self.assertEqual(sign_in(self.client, username="FIXTURE_STAFF").status_code, 429)
        LoginBucket.objects.update(window_start=timezone.now() - timedelta(minutes=11))
        self.assertEqual(sign_in(self.client).status_code, 200)

    def test_source_limit_also_applies_to_unknown_usernames(self):
        sign_in(self.client, username="fixture_missing", password="wrong")
        LoginBucket.objects.filter(key__startswith="source:").update(attempts=50)
        self.assertEqual(sign_in(self.client, username="fixture_another").status_code, 429)
        for key in LoginBucket.objects.values_list("key", flat=True):
            self.assertNotIn("fixture_", key)
            self.assertNotIn("127.0.0.1", key)

    def test_password_change_cannot_bypass_credential_attempt_limit(self):
        sign_in(self.client)
        for _ in range(5):
            response = submit(self.client, PREFIX + "password/", {"old_password": "wrong", "password": NEW_PASSWORD})
            self.assertEqual(response.status_code, 403)
        response = submit(self.client, PREFIX + "password/", {"old_password": PASSWORD, "password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password(PASSWORD))

    def test_credentials_and_session_keys_are_absent_from_audit(self):
        sign_in(self.client)
        key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        content = str(list(AuditLog.objects.values()))
        self.assertNotIn(PASSWORD, content)
        self.assertNotIn(key, content)
        self.assertNotIn(self.client.get(PREFIX + "csrf/").json()["csrf_token"], content)

    def test_identity_changes_invalidate_session_and_metadata_reads_are_current(self):
        sign_in(self.client)
        accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"display_name": "新显示名"})
        self.assertEqual(self.client.get(PREFIX + "me/").json()["display_name"], "新显示名")
        accounts.update_account(actor=self.root, target_id=self.staff.pk, changes={"username": "fixture_renamed"})
        self.assertEqual(self.client.get(PREFIX + "me/").status_code, 401)

    def test_authenticated_superuser_still_has_no_default_business_access(self):
        class UnintegratedView(APIView):
            """测试未显式接入的业务视图，不注册到生产路由。"""

            def get(self, request):
                return Response({"unexpected": True})

        request = APIRequestFactory().get("/fixture-business/")
        force_authenticate(request, self.root)
        self.assertEqual(UnintegratedView.as_view()(request).status_code, 403)
        self.assertFalse(self.root.has_perm("demo.record.action.view"))

    def test_control_capabilities_are_current_and_do_not_expose_roles(self):
        self.assertEqual(self.client.get(PREFIX + "capabilities/").status_code, 401)
        sign_in(self.client)
        self.assertEqual(self.client.get(PREFIX + "capabilities/").json(), {"platform_control": False})
        sign_in(self.client, username=self.root.username)
        self.assertEqual(self.client.get(PREFIX + "capabilities/").json(), {"platform_control": True})
        User.objects.filter(pk=self.root.pk).update(must_change_password=True)
        self.assertEqual(self.client.get(PREFIX + "capabilities/").json(), {"platform_control": False})
