"""完整 Session、统一资源入口、SQL 范围及响应字段链路联验。"""

from django.test import Client, override_settings
from django.core.exceptions import ValidationError
from unittest.mock import patch

from apps.core.models import User
from apps.core.tests.test_authentication import sign_in, submit
from apps.rbac.services.catalog import set_module_enabled
from apps.rbac.tests.test_policy import PolicyFixture


@override_settings(
    ROOT_URLCONF="apps.rbac.tests.policy_api",
    MBOSS_MODULE_DECLARATIONS=("apps.rbac.tests.policy_resources.MODULE", "apps.rbac.declaration.MODULE"),
)
class PolicyAPITests(PolicyFixture):
    """测试接口在正式配置不可访问，虚构金额也必须被后端裁剪。"""

    def setUp(self):
        super().setUp()
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.user.username, password="Fixture!Proof42").status_code, 200)

    def test_menu_does_not_grant_resource_api(self):
        self.configure(menus=("fixture.record.menu.list",))
        self.assertEqual(len(self.client.get("/api/rbac/menus/").json()["menus"]), 1)
        self.assertEqual(self.client.get("/fixture/records/").status_code, 403)

    def test_no_menu_does_not_replace_action_check(self):
        self.configure(self.rule())
        self.assertEqual(self.client.get("/api/rbac/menus/").json()["menus"], [])
        self.assertEqual(self.client.get("/fixture/records/").status_code, 200)

    def test_range_is_applied_before_page_and_count(self):
        self.configure(self.rule())
        response = self.client.get("/fixture/records/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"][0]["id"], self.local.pk)
        self.assertNotIn("amount", response.json()["results"][0])

    def test_detail_unknown_and_outside_id_have_same_response(self):
        self.configure(self.rule())
        outside = self.client.get(f"/fixture/records/{self.outside.pk}/")
        missing = self.client.get("/fixture/records/99999999/")
        self.assertEqual(outside.status_code, 403)
        self.assertEqual(outside.json(), missing.json())

    def test_hidden_sort_and_unapproved_aggregate_are_denied(self):
        self.configure(self.rule(scope="ALL"))
        self.assertEqual(self.client.get("/fixture/records/?ordering=amount").status_code, 403)
        self.assertEqual(self.client.get("/fixture/records/?sum=amount").status_code, 400)

    def test_validation_errors_do_not_reveal_stored_sensitive_values(self):
        self.configure(self.rule("update", fields=(self.field(write=True),)))
        with patch("apps.rbac.tests.policy_api.validate", side_effect=ValidationError("2468.13 is private")):
            response = submit(self.client, f"/fixture/records/{self.local.pk}/", {"amount": "1"}, method="patch")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("2468.13", response.content.decode())

    def test_unexpected_resource_error_is_safe_and_fails_closed(self):
        self.configure(self.rule("update", fields=(self.field(write=True),)))
        with patch("apps.rbac.tests.policy_api.validate", side_effect=ValueError("2468.13 is private")):
            response = submit(self.client, f"/fixture/records/{self.local.pk}/", {"amount": "1"}, method="patch")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("2468.13", response.content.decode())
        self.local.refresh_from_db()
        self.assertEqual(str(self.local.amount), "2468.13")

    def test_project_filter_does_not_expand_authorized_department(self):
        self.configure(self.rule())
        response = self.client.get("/fixture/records/?project=7")
        self.assertEqual(response.json()["count"], 1)

    def test_plain_read_never_grants_patch_and_batch_is_all_or_nothing(self):
        self.configure(self.rule(fields=(self.field(read="PLAIN"),)), self.rule("update", fields=(self.field(write=True),)))
        response = submit(self.client, "/fixture/batch/", [
            {"id": self.local.pk, "values": {"amount": "1.00"}},
            {"id": self.outside.pk, "values": {"amount": "1.00"}},
        ])
        self.assertEqual(response.status_code, 403)
        self.local.refresh_from_db()
        self.assertEqual(str(self.local.amount), "2468.13")

    def test_export_download_use_own_grants_and_revoke_immediately(self):
        self.configure(self.rule(fields=(self.field(read="PLAIN"),)))
        self.assertEqual(self.client.get("/fixture/export/").status_code, 403)
        self.assertEqual(self.client.get("/fixture/download/").status_code, 403)
        self.configure(self.rule("download"), self.rule("export"))
        self.assertEqual(self.client.get("/fixture/download/").status_code, 200)
        response = self.client.get("/fixture/export/")
        self.assertNotIn("amount", response.json()["results"][0])
        self.configure()
        self.assertEqual(self.client.get("/fixture/download/").status_code, 403)

    def test_module_close_removes_menus_and_blocks_all_resource_entries(self):
        self.configure(self.rule(), self.rule("download"), menus=("fixture.record.menu.list",))
        set_module_enabled("fixture", False, actor=self.root, catalog=self.catalog)
        self.assertEqual(self.client.get("/api/rbac/menus/").json()["menus"], [])
        for path in ("/fixture/records/", f"/fixture/records/{self.local.pk}/", "/fixture/download/"):
            self.assertEqual(self.client.get(path).status_code, 403)

    def test_department_change_and_role_revocation_are_effective_without_new_login(self):
        self.configure(self.rule())
        User.objects.filter(pk=self.user.pk).update(department=self.b)
        self.assertEqual(self.client.get(f"/fixture/records/{self.local.pk}/").status_code, 403)
        self.role.is_active = False
        self.role.save()
        self.assertEqual(self.client.get("/fixture/records/").status_code, 403)
