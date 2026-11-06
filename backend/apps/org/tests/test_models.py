from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from apps.core.models import User
from apps.org.models import Department


class DepartmentModelTests(TestCase):
    def test_cyclic_hierarchy_is_rejected(self):
        parent = Department.objects.create(code="parent", name="Parent")
        child = Department.objects.create(code="child", name="Child", parent=parent)
        parent.parent = child
        with self.assertRaises(ValidationError):
            parent.full_clean()

    def test_in_use_department_cannot_be_deleted(self):
        department = Department.objects.create(code="used", name="Used")
        User.objects.create_user(username="manager", department=department)
        with self.assertRaises(ProtectedError):
            department.delete()
