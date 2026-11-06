from django.test import TestCase
from apps.core.models import User


class UserModelTests(TestCase):
    def test_regular_account_has_no_implicit_business_privileges(self):
        user = User.objects.create_user(username="manager", password="test-only-password")
        self.assertTrue(user.check_password("test-only-password"))
        self.assertNotEqual(user.password, "test-only-password")
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.roles.exists())
        self.assertFalse(user.has_perm("demo.salary.action.view"))

    def test_missing_password_creates_unusable_password(self):
        user = User.objects.create_user(username="no-login-yet")
        self.assertFalse(user.has_usable_password())

    def test_regular_creation_cannot_request_superuser(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(username="escalate", is_superuser=True)

    def test_superuser_requires_explicit_valid_creation(self):
        with self.assertRaises(ValueError):
            User.objects.create_superuser(username="no-password")
        user = User.objects.create_superuser(username="recovery", password="test-only-recovery")
        self.assertTrue(user.is_superuser)
        self.assertFalse(user.has_perm("demo.salary.action.view"))
