"""部门 HTTP 接入验证父链、审计回滚与超级控制面边界。"""

from unittest.mock import patch

from django.db import DatabaseError
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.org.models import Department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class DepartmentAPITests(TestCase):
    """正式路由调用已有串行事务服务，不绕过树校验直接保存。"""

    def setUp(self):
        synchronize_catalog(get_catalog())
        self.root = User.objects.create_superuser("fixture_root", PASSWORD, must_change_password=False)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, username=self.root.username)
        self.parent = Department.objects.create(code="parent", name="上级")
        self.child = Department.objects.create(code="child", name="下级", parent=self.parent)
        self.path = f"/api/org/departments/{self.parent.pk}/"

    def test_create_and_read_minimal_department(self):
        response = submit(self.client, "/api/org/departments/", {"code": "new", "name": "新部门", "parent_id": self.parent.pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(set(response.json()), {"id", "code", "name", "parent_id", "is_active", "sort_order"})
        detail = self.client.get(f'/api/org/departments/{response.json()["id"]}/')
        self.assertEqual(detail.json(), response.json())

    def test_automatic_code_skips_disabled_legacy_and_stays_fixed(self):
        Department.objects.create(code="d0001", name="历史部门", is_active=False)
        created = submit(self.client, "/api/org/departments/", {"name": "运营部"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["code"], "D0002")
        path = f'/api/org/departments/{created.json()["id"]}/'
        self.assertEqual(submit(self.client, path, {"name": "运营中心", "parent_id": self.parent.pk}, method="patch").status_code, 204)
        self.assertEqual(submit(self.client, path, {"code": "D7777"}, method="patch").status_code, 400)
        self.assertEqual(self.client.get(path).json()["code"], "D0002")
        self.assertEqual(submit(self.client, "/api/org/departments/", {"name": "旧端重复", "code": "D0002"}).status_code, 400)

    def test_cycle_is_rejected_and_parent_remains_unchanged(self):
        response = submit(self.client, self.path, {"parent_id": self.child.pk}, method="patch")
        self.assertEqual(response.status_code, 400)
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.parent_id)

    def test_empty_unknown_and_missing_parent_inputs_are_rejected(self):
        for payload in ({}, {"users": [self.root.pk]}, {"parent_id": 99999999}, {"sort_order": -1}):
            self.assertEqual(submit(self.client, self.path, payload, method="patch").status_code, 400)
        self.assertEqual(submit(self.client, "/api/org/departments/", {"code": "missing_name"}).status_code, 400)

    def test_audit_failure_rolls_back_tree_change(self):
        with patch("apps.org.services.departments.record_change", side_effect=DatabaseError("private parent data")):
            response = submit(self.client, self.path, {"name": "不能提交"}, method="patch")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private", response.content.decode())
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.name, "上级")

    def test_missing_detail_and_update_are_safe_and_delete_is_unavailable(self):
        path = "/api/org/departments/99999999/"
        missing = self.client.get(path)
        update = submit(self.client, path, {"name": "不存在"}, method="patch")
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(update.json(), missing.json())
        self.assertEqual(submit(self.client, self.path, {}, method="delete").status_code, 405)
        self.assertTrue(Department.objects.filter(pk=self.parent.pk).exists())
