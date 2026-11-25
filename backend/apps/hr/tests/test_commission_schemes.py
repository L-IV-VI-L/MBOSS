"""独立方案与项目人员选择的权限和写入边界。"""

from uuid import uuid4
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from apps.hr.models import CommissionScheme, ProjectSchemeOption, PersonalSchemeChoice, Position
from apps.hr.tests import test_performance_inputs as fx
from apps.hr.services.commission_schemes import normalize_rule
from django.core.exceptions import ValidationError


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CommissionSchemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.admin = User.objects.create_superuser(
            "scheme_admin", PASSWORD, must_change_password=False
        )
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, self.admin.username)
        self.api = "/api/hr/performance-schemes/"
        self.data = {
            "plan_name": "个人方案",
            "basis": "NET_PROFIT",
            "rule": {"kind": "RANK", "rates": ["5", "2.50"]},
            "manual_adjustment": True,
        }

    def test_independent_library_and_invalid_percent(self):
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        self.assertEqual(ProjectSchemeOption.objects.count(), 0)
        self.assertEqual(PersonalSchemeChoice.objects.count(), 0)
        self.assertEqual(
            self.client.get(self.api).json()["results"][0]["rule"], self.data["rule"]
        )
        for rule in (
            {"kind": "EQUAL", "rate": "100.1"},
            {"kind": "RANK", "rates": []},
            {"kind": "ROI", "rate": "1"},
        ):
            with self.assertRaises(ValidationError):
                normalize_rule(rule)
        self.assertEqual(
            submit(self.client, self.api, self.data | {"basis": "ROI"}).status_code, 400
        )
        self.assertEqual(CommissionScheme.objects.count(), 1)

    def test_soft_link_is_repeatable_and_invalid_member_does_not_change_it(self):
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        scheme = CommissionScheme.objects.get()
        project = self.managed_members[0].project
        path = f"/api/hr/scheme-bindings/{project.pk}/"
        data = {"scheme_id": scheme.pk, "audience": "PROJECT"}
        for _ in range(2):
            self.assertEqual(submit(self.client, path, data).status_code, 204)
        self.assertEqual(ProjectSchemeOption.objects.count(), 1)
        self.assertEqual(self.client.get(path).json()["choices"], [])
        self.assertEqual(
            submit(
                self.client,
                path,
                data | {"audience": "PERSON", "employee_id": 99999999},
            ).status_code,
            403,
        )
        self.assertFalse(PersonalSchemeChoice.objects.exists())

    def test_scheme_creator_can_work_without_project_access(self):
        dept = self.managed_members[0].project.department
        user = create_operator(
            admin=self.admin,
            catalog=self.catalog,
            username="scheme_hr",
            password=PASSWORD,
            department=dept,
            department_ids=[dept.pk],
            rights={"hr.commission_scheme": "view create"},
            menus={"hr.commission_scheme"},
        )
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, user.username)
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        scheme = CommissionScheme.objects.get()
        path = f"/api/hr/scheme-bindings/{self.managed_members[0].project_id}/"
        self.assertEqual(
            submit(
                self.client, path, {"scheme_id": scheme.pk, "audience": "PROJECT"}
            ).status_code,
            403,
        )
        self.assertFalse(ProjectSchemeOption.objects.exists())

    def test_net_settlement_position_scheme_retries_keep_one_record(self):
        """岗位方案可在无项目时创建，重复保存使用同一请求编号。"""
        position = Position.objects.create(
            code="host", name="主播", department=self.managed_members[0].project.department
        )
        payload = self.data | {
            "basis": "NET_SETTLEMENT",
            "rule": {"kind": "POSITION", "rate": "4.5", "position_id": position.pk},
        }
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        for _ in range(2):
            self.assertEqual(submit(self.client, self.api, payload).status_code, 204)
        self.assertEqual(CommissionScheme.objects.count(), 1)
        self.assertEqual(CommissionScheme.objects.get().rule, payload["rule"])
        self.assertEqual(submit(self.client, self.api, payload | {"plan_name": "另一个方案"}).status_code, 400)
        position.is_active = False
        position.save(update_fields=["is_active"])
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        self.assertEqual(submit(self.client, self.api, payload).status_code, 403)
        self.assertFalse(ProjectSchemeOption.objects.exists())
