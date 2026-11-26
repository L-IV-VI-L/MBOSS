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

    def test_created_location_identifies_exact_scheme_and_respects_read_grants(self):
        """同名的新方案有独立位置，同键重送定位原单，只写账号不领取位置。"""
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        first = submit(self.client, self.api, self.data)
        self.assertEqual(first.status_code, 204)
        self.assertEqual(submit(self.client, self.api, self.data)["Location"], first["Location"])
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        second = submit(self.client, self.api, self.data | {"rule": {"kind":"EQUAL", "rate":"2.5"}})
        self.assertNotEqual(first["Location"], second["Location"])
        for response, kind in ((first, "RANK"), (second, "EQUAL")):
            detail = self.client.get(response["Location"])
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["rule"]["kind"], kind)
            self.assertEqual(response["Location"], f'{self.api}{detail.json()["id"]}/')
        dept = self.projects[0].department
        writer = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_write", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={"hr.commission_scheme":"create"}, menus=())
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, writer.username)
        saved = submit(self.client, self.api, self.data)
        self.assertEqual(saved.status_code, 204)
        self.assertNotIn("Location", saved)
        self.assertEqual(self.client.get(first["Location"]).status_code, 403)

    def test_hr_project_selector_checks_department_fields_and_current_grants(self):
        """只有方案菜单的 HR 仍可软关联本部门；同名项目也依编号裁剪后分页。"""
        from apps.org.models import Department
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import replace_authorizations
        own, outside = self.projects
        outside.department = Department.objects.create(code="OUT", name="其他部门")
        outside.name = own.name
        outside.save(update_fields=["department", "name"])
        dept = own.department
        rights = {"hr.commission_scheme":"view create", "hr.scheme_choice":"view create", "pm.project":"view"}
        user = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_link", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights=rights, menus=("hr.commission_scheme",),
            read_fields={"pm.project":("name",)})
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, user.username)
        options = self.api+"project-options/"
        self.assertTrue(self.client.get(self.api).json()["capabilities"]["can_choose_project"])
        result = self.client.get(options, {"page_size":1}).json()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"], [{"id":own.pk, "name":own.name}])
        saved = submit(self.client, self.api, self.data)
        scheme_id = self.client.get(saved["Location"]).json()["id"]
        payload = {"scheme_id":scheme_id, "audience":"PROJECT"}
        self.assertEqual(submit(self.client, f"/api/hr/scheme-bindings/{outside.pk}/", payload).status_code, 403)
        self.assertEqual(submit(self.client, f"/api/hr/scheme-bindings/{own.pk}/", payload).status_code, 204)
        self.assertFalse(PersonalSchemeChoice.objects.exists())
        role = Role.objects.get(code=user.username)
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=())
        self.assertEqual(self.client.get(options).status_code, 403)
        self.assertEqual(self.client.get(saved["Location"]).status_code, 403)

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
        self.assertFalse(self.client.get(self.api).json()["capabilities"]["can_choose_project"])
        self.assertEqual(self.client.get(self.api+"project-options/").status_code, 403)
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
