"""部门维护的服务保护与审计原子性，员工任职历史不在本服务职责内。"""

from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from django.test import TestCase, override_settings

from apps.core.models import User
from apps.org.models import Department
from apps.org.services.departments import save_department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import build_catalog


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DepartmentServiceTests(TestCase):
    """所有树变更通过控制锁；拒绝普通调用者及部分提交。"""

    def setUp(self):
        synchronize_catalog(build_catalog(()))
        self.root = User.objects.create_superuser("org_fixture_root", "Fixture!Proof42", must_change_password=False)
        self.user = User.objects.create_user("org_fixture_user", "Fixture!Proof42", must_change_password=False)

    def test_creation_and_parent_change_use_control_service(self):
        parent = save_department(actor=self.root, values={"code": "p", "name": "父部门"})
        child = save_department(actor=self.root, values={"code": "c", "name": "子部门", "parent_id": parent.pk})
        self.assertEqual(child.parent_id, parent.pk)
        with self.assertRaises(ValidationError):
            save_department(actor=self.root, department_id=parent.pk, values={"parent_id": child.pk})

    def test_ordinary_actor_and_invalid_parent_types_are_rejected(self):
        with self.assertRaises(PermissionDenied):
            save_department(actor=self.user, values={"code": "bad", "name": "拒绝"})
        with self.assertRaises(ValidationError):
            save_department(actor=self.root, values={"code": "bad", "name": "拒绝", "parent_id": True})

    def test_audit_failure_rolls_back_department_creation(self):
        with patch("apps.org.services.departments.record_change", side_effect=DatabaseError("测试审计故障")), self.assertRaises(DatabaseError):
            save_department(actor=self.root, values={"name": "拒绝"})
        self.assertFalse(Department.objects.exists())
        self.assertEqual(save_department(actor=self.root, values={"name": "成功"}).code, "D0001")
