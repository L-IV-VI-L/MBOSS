"""真实 Session、隔离磁盘和迁移库验证文件边界；不写实际运行资料目录。"""

from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog, PrivateFile
from apps.infra.services import private_files
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class PrivateFileTests(TestCase):
    """敏感动作必须显式授权；客户端名、请求地址均不是访问凭证。"""

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(prefix="mboss_files_"))
        self.runtime = Path(directory)
        self.storage = self.runtime / "uploads" / "private-files"
        self.enterContext(override_settings(MBOSS_RUNTIME_ROOT=self.runtime, MBOSS_PRIVATE_FILE_ROOT=self.storage))
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog)
        self.root = User.objects.create_superuser("file_root", PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user("file_staff", PASSWORD, must_change_password=False)
        self.other = User.objects.create_user("file_other", PASSWORD, must_change_password=False)
        self.role = create_role(actor=self.root, catalog=self.catalog, code="file_manager", name="文件管理")
        set_module_enabled("infra", True, actor=self.root, catalog=self.catalog)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.role.pk, user_id=self.staff.pk)
        self.configure()
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.staff.username).status_code, 200)
        self.url = "/api/infra/files/"

    def configure(self, *, actions=("view", "create", "download", "delete"), scope="SELF", content="PLAIN", names=True, write=True):
        """独立构造动作策略，支持验证 view 与 download 的字段不能互补。"""
        grants = []
        for action in actions:
            fields = []
            if action in {"view", "download"}:
                fields = [FieldRule(f"infra.file.field.{key}", "PLAIN") for key in ("size_bytes", "media_type", "expires_at")]
                if names:
                    fields.append(FieldRule("infra.file.field.filename", "PLAIN"))
            if action == "download":
                fields.append(FieldRule("infra.file.field.content", content))
            if action == "create" and write:
                fields = [FieldRule(f"infra.file.field.{key}", can_write=True) for key in ("filename", "content")]
            grants.append(GrantRule(f"infra.file.action.{action}", scope, fields=tuple(fields)))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.role.pk, grants=tuple(grants), menus=("infra.file.menu.manage",))

    def upload(self, name="样例.txt", content=b"file test", **extra):
        """每次取得 CSRF token，原始正文不经 JSON 序列化。"""
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        # Django 测试客户端默认给空正文省略类型/长度，显式模拟浏览器上传协议。
        extra.setdefault("CONTENT_TYPE", "application/octet-stream")
        extra.setdefault("CONTENT_LENGTH", str(len(content)))
        return self.client.post(self.url, data=content, content_type="application/octet-stream",
                                HTTP_X_FILE_NAME=quote(name), HTTP_X_CSRFTOKEN=token, **extra)

    def fixture(self):
        """通过真实上传建立对象，避免手写元数据绕过落盘校验。"""
        self.assertEqual(self.upload().status_code, 204)
        row = PrivateFile.objects.latest("pk")
        return row, f"{self.url}{row.pk}/download/"

    def test_roundtrip_and_safe_headers(self):
        row, url = self.fixture()
        result = self.client.get(url)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(b"".join(result.streaming_content), b"file test")
        self.assertEqual(result["Content-Type"], "application/octet-stream")
        self.assertIn("attachment;", result["Content-Disposition"])
        self.assertEqual(result["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", result["Cache-Control"])
        self.assertEqual(row.owner_user_id, self.staff.pk)
        self.assertLess(abs((row.expires_at - row.created_at).total_seconds() - 604800), 2)
        self.assertTrue(AuditLog.objects.filter(resource_code="infra.file", action="policy.read", target_id=str(row.pk)).exists())

    def test_metadata_never_returns_internal_values(self):
        row, _ = self.fixture()
        result = self.client.get(self.url).json()
        self.assertTrue(result["can_upload"])
        self.assertEqual(set(result["results"][0]), {*private_files.METADATA, "can_download", "can_revoke"})
        self.assertNotIn(row.storage_key, str(result))
        self.assertNotIn(row.sha256, str(result))

    def test_superuser_and_menu_do_not_grant_resources(self):
        self.configure(actions=())
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.upload().status_code, 403)
        other_client = Client(enforce_csrf_checks=True)
        sign_in(other_client, self.root.username)
        self.assertEqual(other_client.get(self.url).status_code, 403)

    def test_upload_only_does_not_grant_view(self):
        self.configure(actions=("create",))
        self.assertEqual(self.upload().status_code, 204)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_view_does_not_grant_download_or_upload(self):
        row, url = self.fixture()
        self.configure(actions=("view",))
        data = self.client.get(self.url).json()
        self.assertFalse(data["can_upload"])
        self.assertFalse(data["results"][0]["can_download"])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.upload().status_code, 403)

    def test_download_without_view_is_supported(self):
        _, url = self.fixture()
        self.configure(actions=("download",))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # 消费测试客户端的流式包装器，由它关闭句柄并管理 request_finished 信号。
        b"".join(response.streaming_content)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_masked_and_hidden_content_cannot_download(self):
        _, url = self.fixture()
        for state in ("MASKED", "HIDDEN"):
            self.configure(content=state)
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_hidden_filename_uses_safe_generic_download_name(self):
        row, url = self.fixture()
        self.configure(names=False)
        self.assertNotIn("filename", self.client.get(self.url).json()["results"][0])
        response = self.client.get(url)
        self.assertIn(f'filename="file-{row.pk}.bin"', response["Content-Disposition"])
        b"".join(response.streaming_content)

    def test_create_requires_both_writable_fields(self):
        self.configure(write=False)
        self.assertEqual(self.upload().status_code, 403)
        self.assertFalse(self.storage.exists())

    def test_self_scope_filters_before_count_and_download(self):
        row, url = self.fixture()
        row.owner_user = self.other
        row.save(update_fields=("owner_user",))
        self.assertEqual(self.client.get(self.url).json()["count"], 0)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(submit(self.client, f"{self.url}{row.pk}/", {}, method="delete").status_code, 403)

    def test_other_role_fields_cannot_cross_scope(self):
        row, url = self.fixture()
        row.owner_user = self.other
        row.save(update_fields=("owner_user",))
        broad = create_role(actor=self.root, catalog=self.catalog, code="file_broad", name="广范围")
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=broad.pk,
                               grants=(GrantRule("infra.file.action.download", "ALL"),))
        assign_role(actor=self.root, catalog=self.catalog, role_id=broad.pk, user_id=self.staff.pk)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_department_snapshot_is_server_owned(self):
        department = Department.objects.create(code="files", name="文件部")
        self.staff.department = department
        self.staff.save(update_fields=("department",))
        self.configure(scope="DEPT")
        row, url = self.fixture()
        self.assertEqual(row.department_id, department.pk)
        self.staff.department = None
        self.staff.save(update_fields=("department",))
        self.assertEqual(self.client.get(url).status_code, 403)
        row.refresh_from_db()
        self.assertEqual(row.department_id, department.pk)

    def test_revocation_blocks_old_url_and_retains_blob(self):
        row, url = self.fixture()
        self.assertEqual(submit(self.client, f"{self.url}{row.pk}/", {}, method="delete").status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(self.url).json()["count"], 0)
        self.assertTrue(private_files.private_path(row.storage_key).is_file())

    def test_expired_file_disappears_before_pagination(self):
        row, url = self.fixture()
        row.expires_at = timezone.now() - timedelta(seconds=1)
        row.save(update_fields=("expires_at",))
        self.assertEqual(self.client.get(self.url).json()["count"], 0)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_old_session_rechecks_role_and_module(self):
        _, url = self.fixture()
        self.configure(actions=("view",))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.configure()
        set_module_enabled("infra", False, actor=self.root, catalog=self.catalog)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_unsafe_filename_and_type_are_rejected(self):
        for name in ("../x.txt", "a/b.txt", "a\\b.txt", "a:1.txt", "CON.txt", "x.txt ", "x\n.txt", "x.exe", "x.html", "x.txt\x00"):
            with self.subTest(name=name):
                self.assertEqual(self.upload(name).status_code, 400)
        self.assertFalse(PrivateFile.objects.exists())

    def test_signature_and_text_validation(self):
        for name, content in (("x.pdf", b"html"), ("x.png", b"bad"), ("x.jpg", b"bad"), ("x.txt", b"a\x00"), ("x.csv", b"\xff"), ("x.docx", b"bad")):
            self.assertEqual(self.upload(name, content).status_code, 400)

    def test_office_archive_structure_and_macro_rejection(self):
        for extra, expected in ((None, 204), ("word/vbaProject.bin", 400), ("../bad", 400)):
            buffer = BytesIO()
            with ZipFile(buffer, "w") as archive:
                archive.writestr("[Content_Types].xml", "types")
                archive.writestr("word/document.xml", "document")
                if extra:
                    archive.writestr(extra, "payload")
            self.assertEqual(self.upload("x.docx", buffer.getvalue()).status_code, expected)

    def test_empty_oversized_and_length_mismatch(self):
        self.assertEqual(self.upload(content=b"").status_code, 400)
        with override_settings(MBOSS_FILE_MAX_BYTES=4):
            self.assertEqual(self.upload().status_code, 413)
        with self.assertRaises(ValidationError):
            private_files.upload(actor=self.staff, name="x.txt", stream=BytesIO(b"a"), length=2)

    def test_protocol_query_csrf_and_media_type(self):
        self.assertEqual(self.client.post(self.url, data=b"x", content_type="application/octet-stream", HTTP_X_FILE_NAME="a.txt").status_code, 403)
        self.assertEqual(submit(self.client, self.url, {"filename": "x.txt", "owner_user_id": self.other.pk}).status_code, 415)
        self.assertEqual(self.client.get(self.url + "?owner_user_id=1").status_code, 400)

    def test_write_audit_failure_removes_only_new_blob(self):
        row, _ = self.fixture()
        with patch("apps.infra.services.private_files.record_change", side_effect=DatabaseError):
            self.assertEqual(self.upload().status_code, 503)
        self.assertEqual(PrivateFile.objects.count(), 1)
        self.assertEqual(list(self.storage.iterdir()), [private_files.private_path(row.storage_key)])

    def test_revoke_audit_failure_rolls_back(self):
        row, _ = self.fixture()
        with patch("apps.infra.services.private_files.record_change", side_effect=DatabaseError):
            self.assertEqual(submit(self.client, f"{self.url}{row.pk}/", {}, method="delete").status_code, 503)
        row.refresh_from_db()
        self.assertIsNone(row.revoked_at)

    def test_read_audit_failure_sends_no_file(self):
        _, url = self.fixture()
        with patch("apps.infra.services.private_files.record_read", side_effect=DatabaseError):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.streaming)

    def test_tampering_missing_blob_and_bad_key_fail_closed(self):
        row, url = self.fixture()
        path = private_files.private_path(row.storage_key)
        path.write_bytes(b"tampered")
        self.assertEqual(self.client.get(url).status_code, 400)
        path.unlink()
        self.assertEqual(self.client.get(url).status_code, 503)
        row.storage_key = "../outside"
        row.save(update_fields=("storage_key",))
        self.assertEqual(self.client.get(url).status_code, 400)

    def test_linked_and_outside_roots_are_rejected(self):
        with override_settings(MBOSS_PRIVATE_FILE_ROOT=self.runtime.parent / "outside"):
            self.assertEqual(self.upload().status_code, 400)
        with patch.object(Path, "is_junction", return_value=True):
            self.assertEqual(self.upload().status_code, 400)
        self.assertFalse(PrivateFile.objects.exists())
