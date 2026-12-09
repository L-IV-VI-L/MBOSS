"""使用正式 Session/CSRF 路由验证控制面与受限委派，确保 HTTP 不能绕过服务边界。"""

from unittest.mock import patch

from django.db import DatabaseError
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog
from apps.rbac.models import Grant, Role, RoleDelegation, UserRole
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations, set_delegation
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ManagementAPITests(TestCase):
    """测试夹具只存在于随机隔离库，超级与普通账号都通过真实登录取会话。"""

    def setUp(self):
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog)
        self.root = User.objects.create_superuser("fixture_root", PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user("fixture_staff", PASSWORD, must_change_password=False)
        self.recipient = User.objects.create_user("fixture_recipient", PASSWORD, must_change_password=False)
        set_module_enabled("rbac", True, actor=self.root, catalog=self.catalog)
        self.manager = create_role(actor=self.root, catalog=self.catalog, code="manager", name="任意管理名称")
        self.target = create_role(actor=self.root, catalog=self.catalog, code="ordinary", name="普通角色", protected=False)
        self.client = Client(enforce_csrf_checks=True)
        self.staff_client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.root.username).status_code, 200)
        self.assertEqual(sign_in(self.staff_client).status_code, 200)
        self.role_url = f"/api/rbac/roles/{self.target.pk}/"
        self.member_url = self.role_url + f"members/{self.recipient.pk}/"

    def enable_manager(self, *, assign=True, edit=True, read=False):
        """分别提供管理动作、字段及委派，不让角色名称参与授权。"""
        grants = []
        for enabled, action, fields in ((assign, "assign", ("members",)), (edit, "edit", ("name", "description", "is_active"))):
            if enabled:
                grants.append(GrantRule(f"rbac.role.action.{action}", "ALL", fields=tuple(
                    FieldRule(f"rbac.role.field.{key}", "PLAIN" if read else "HIDDEN", True) for key in fields
                )))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, grants=tuple(grants))
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.staff.pk)
        set_delegation(actor=self.root, catalog=self.catalog, manager_role_id=self.manager.pk,
                       target_role_id=self.target.pk, can_assign=assign, can_edit=edit)

    def test_anonymous_and_ordinary_cannot_read_control_plane(self):
        for path in ("/api/rbac/roles/", self.role_url, self.role_url + "authorizations/", self.role_url + "members/",
                     self.role_url + "delegations/", "/api/rbac/modules/", "/api/rbac/permissions/", "/api/org/departments/"):
            with self.subTest(path=path):
                self.assertEqual(Client().get(path).status_code, 401)
                self.assertEqual(self.staff_client.get(path).status_code, 403)

    def test_batch_members_is_atomic_repeatable_and_preserves_other_roles(self):
        url = self.role_url + "members/batch/"
        ids = [self.staff.pk, self.recipient.pk]
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.staff.pk)
        before = AuditLog.objects.filter(action="role.assign").count()
        for count in (2, 0):
            self.assertEqual(submit(self.client, url, {"operation":"add", "user_ids":ids}).json(), {"changed":count})
        self.assertEqual(AuditLog.objects.filter(action="role.assign").count(), before + 2)
        self.assertEqual(submit(self.client, url, {"operation":"remove", "user_ids":[ids[0], 999999]}).status_code, 403)
        self.assertEqual(set(self.target.users.values_list("pk", flat=True)), set(ids))
        self.assertEqual(submit(self.client, url, {"operation":"remove", "user_ids":ids}).json(), {"changed":2})
        self.assertTrue(self.manager.users.filter(pk=self.staff.pk).exists())
        self.assertEqual(submit(self.client, url, {"operation":"add", "user_ids":[ids[0],ids[0]]}).status_code, 400)

    def test_role_member_candidates_search_before_paging(self):
        search = self.role_url + "members/search/"
        for i in range(25):
            User.objects.create_user(f"lookup_{i:02d}", display_name="同岗位")
        first = submit(self.client, search, {"query":"同岗位"}).json()
        second = submit(self.client, search, {"query":"同岗位", "page":2}).json()
        self.assertEqual((len(first["results"]), first["more"], len(second["results"]), second["more"]), (20, True, 5, False))
        user = second["results"][-1]
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.target.pk, user_id=user["id"])
        self.assertEqual(submit(self.client, search, {"query":user["username"]}).json()["results"], [])
        self.assertEqual(submit(self.staff_client, search, {"query":"同岗位"}).status_code, 403)

    def test_first_password_change_is_required_for_management(self):
        User.objects.filter(pk=self.root.pk).update(must_change_password=True)
        self.assertEqual(self.client.get("/api/rbac/roles/").status_code, 403)
        self.assertEqual(submit(self.client, self.role_url, {"name": "拒绝"}, method="patch").status_code, 403)

    def test_create_role_is_empty_and_protected_by_default(self):
        response = submit(self.client, "/api/rbac/roles/", {"code": "new_role", "name": "新角色"})
        self.assertEqual(response.status_code, 201)
        role = Role.objects.get(pk=response.json()["id"])
        self.assertTrue(role.is_protected)
        self.assertFalse(role.grants.exists())
        self.assertFalse(role.users.exists())
        self.assertTrue(AuditLog.objects.filter(action="role.create", target_id=str(role.pk)).exists())

    def test_unknown_protection_or_identity_fields_are_rejected(self):
        self.enable_manager()
        for payload in ({"is_protected": False}, {"is_builtin": True}, {"grants": []}, {"actor": self.root.pk}):
            with self.subTest(payload=payload):
                response = submit(self.staff_client, self.role_url, payload, method="patch")
                self.assertEqual(response.status_code, 400)
        self.target.refresh_from_db()
        self.assertEqual(self.target.name, "普通角色")

    def test_write_only_delegation_does_not_leak_metadata_or_accounts(self):
        self.enable_manager()
        response = submit(self.staff_client, self.role_url, {"name": "已修改"}, method="patch")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        response = submit(self.staff_client, self.member_url, {}, method="put")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertTrue(UserRole.objects.filter(role=self.target, user=self.recipient).exists())
        self.assertEqual(self.staff_client.get(self.role_url).status_code, 403)
        self.assertEqual(self.staff_client.get(self.role_url + "members/").status_code, 403)

    def test_action_and_delegation_are_both_required(self):
        self.enable_manager()
        RoleDelegation.objects.all().delete()
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="put").status_code, 403)
        self.enable_manager()
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, grants=())
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="put").status_code, 403)
        self.assertFalse(UserRole.objects.filter(role=self.target, user=self.recipient).exists())

    def test_assignment_and_edit_capabilities_remain_independent(self):
        self.enable_manager(assign=True, edit=False)
        self.assertEqual(submit(self.staff_client, self.role_url, {"name": "拒绝"}, method="patch").status_code, 403)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="put").status_code, 204)
        self.enable_manager(assign=False, edit=True)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="delete").status_code, 403)
        self.assertEqual(submit(self.staff_client, self.role_url, {"name": "可编辑"}, method="patch").status_code, 204)

    def test_self_and_protected_accounts_and_roles_are_not_assignable(self):
        self.enable_manager()
        for user in (self.staff, self.root):
            response = submit(self.staff_client, self.role_url + f"members/{user.pk}/", {}, method="put")
            self.assertEqual(response.status_code, 403)
        protected_url = f"/api/rbac/roles/{self.manager.pk}/members/{self.recipient.pk}/"
        self.assertEqual(submit(self.staff_client, protected_url, {}, method="put").status_code, 403)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.recipient.pk)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="put").status_code, 403)

    def test_protected_existing_member_blocks_metadata_edit(self):
        self.enable_manager()
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.target.pk, user_id=self.staff.pk)
        response = submit(self.staff_client, self.role_url, {"is_active": False}, method="patch")
        self.assertEqual(response.status_code, 403)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_active)

    def test_revoke_and_module_disable_apply_without_new_login(self):
        self.enable_manager()
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="put").status_code, 204)
        delegation_url = f"/api/rbac/roles/{self.manager.pk}/delegations/{self.target.pk}/"
        self.assertEqual(submit(self.client, delegation_url, {"can_assign": False, "can_edit": False}, method="put").status_code, 204)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="delete").status_code, 403)
        self.enable_manager()
        self.assertEqual(submit(self.client, "/api/rbac/modules/rbac/", {"enabled": False}, method="patch").status_code, 204)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="delete").status_code, 403)
        # 超级控制面仍可恢复关闭模块，不把恢复能力传播给普通业务入口。
        self.assertEqual(submit(self.client, "/api/rbac/modules/rbac/", {"enabled": True}, method="patch").status_code, 204)
        self.assertEqual(submit(self.staff_client, self.member_url, {}, method="delete").status_code, 204)

    def test_privileged_writes_are_not_implied_by_ordinary_delegation(self):
        self.enable_manager()
        for path, method, payload in (
            ("/api/rbac/roles/", "post", {"code": "illegal", "name": "拒绝"}),
            (self.role_url + "protection/", "put", {"protected": True}),
            (self.role_url + "authorizations/", "put", {"grants": [], "menus": []}),
            (f"/api/rbac/roles/{self.manager.pk}/delegations/{self.target.pk}/", "put", {"can_assign": True, "can_edit": True}),
            ("/api/rbac/modules/rbac/", "patch", {"enabled": False}),
            ("/api/org/departments/", "post", {"code": "illegal", "name": "拒绝"}),
        ):
            with self.subTest(path=path):
                self.assertEqual(submit(self.staff_client, path, payload, method=method).status_code, 403)

    def test_full_authorization_replacement_round_trip_and_explicit_revoke(self):
        path = f"/api/rbac/roles/{self.manager.pk}/authorizations/"
        payload = {"menus": [], "grants": [{"action": "rbac.role.action.edit", "scope": "ALL", "fields": [
            {"code": "rbac.role.field.name", "read_state": "HIDDEN", "can_write": True}]}]}
        self.assertEqual(submit(self.client, path, payload, method="put").status_code, 204)
        actual = self.client.get(path).json()
        self.assertEqual(actual["grants"][0]["fields"], payload["grants"][0]["fields"])
        self.assertEqual(actual["grants"][0]["departments"], [])
        # 缺省整个配置部分不能被误当成撤权；必须明确提交两个集合。
        self.assertEqual(submit(self.client, path, {"grants": []}, method="put").status_code, 400)
        self.assertTrue(self.manager.grants.exists())
        self.assertEqual(submit(self.client, path, {"grants": [], "menus": []}, method="put").status_code, 204)
        self.assertFalse(self.manager.grants.exists())

    def test_bad_nested_authorization_preserves_previous_grants(self):
        self.enable_manager()
        path = f"/api/rbac/roles/{self.manager.pk}/authorizations/"
        before = list(Grant.objects.filter(role=self.manager).values_list("pk", flat=True))
        for rule, status in (
            ({"action": "rbac.role.action.edit", "scope": "PROJECT"}, 400),
            ({"action": "rbac.role.action.edit", "scope": "ALL", "extra": True}, 400),
            ({"action": "rbac.role.action.edit", "scope": "ALL", "fields": [{"code": "unknown.record.field.amount"}]}, 403),
            ({"action": "rbac.role.action.edit", "scope": "ALL", "departments": [1]}, 403),
        ):
            with self.subTest(rule=rule):
                response = submit(self.client, path, {"grants": [rule], "menus": []}, method="put")
                self.assertEqual(response.status_code, status)
                self.assertEqual(list(Grant.objects.filter(role=self.manager).values_list("pk", flat=True)), before)

    def test_sensitive_grant_cannot_be_assigned_to_ordinary_role(self):
        payload = {"menus": [], "grants": [{"action": "rbac.role.action.assign", "scope": "ALL"}]}
        self.assertEqual(submit(self.client, self.role_url + "authorizations/", payload, method="put").status_code, 400)
        self.assertFalse(self.target.grants.exists())

    def test_success_audit_failure_rolls_back_write_and_hides_error(self):
        with patch("apps.rbac.services.authorization.record_change", side_effect=DatabaseError("private SQL credential")):
            response = submit(self.client, self.role_url, {"name": "不能提交"}, method="patch")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "service_unavailable")
        self.assertNotIn("private", response.content.decode())
        self.target.refresh_from_db()
        self.assertEqual(self.target.name, "普通角色")

    def test_missing_and_forbidden_targets_have_identical_response(self):
        self.enable_manager()
        forbidden = submit(self.staff_client, f"/api/rbac/roles/{self.manager.pk}/", {"name": "拒绝"}, method="patch")
        missing = submit(self.staff_client, "/api/rbac/roles/99999999/", {"name": "拒绝"}, method="patch")
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden.json(), missing.json())

    def test_csrf_and_invalid_json_prevent_mutation(self):
        self.assertEqual(self.client.patch(self.role_url, data='{}', content_type="application/json").status_code, 403)
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        response = self.client.patch(self.role_url, data='{"name":', content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {"code", "detail"})
        self.target.refresh_from_db()
        self.assertEqual(self.target.name, "普通角色")

    def test_lists_share_bounded_pagination_and_reject_query_inference(self):
        for path in ("/api/core/accounts/", "/api/rbac/roles/", "/api/rbac/modules/", "/api/rbac/permissions/", "/api/org/departments/"):
            with self.subTest(path=path):
                response = self.client.get(path, {"page_size": 1})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(set(response.json()), {"count", "next", "previous", "results"})
                self.assertLessEqual(len(response.json()["results"]), 1)
                for query in ("page_size=101", "page=0", "page_size=bad", "ordering=password", "page=1&page=2"):
                    self.assertEqual(self.client.get(path + "?" + query).status_code, 400)
        self.assertEqual(self.client.get("/api/rbac/roles/?page=99999").status_code, 404)

    def test_catalog_and_member_outputs_do_not_expand_internal_fields(self):
        self.enable_manager()
        modules = self.client.get("/api/rbac/modules/").json()["results"]
        self.assertEqual([row["code"] for row in modules], sorted(self.catalog.modules))
        permissions = self.client.get("/api/rbac/permissions/").json()["results"]
        self.assertTrue(permissions)
        for item in permissions:
            resource = self.catalog.resources[item["resource"]]
            self.assertEqual(item["resource_name"], resource.name)
            self.assertEqual(item["module_name"], self.catalog.modules[item["module"]].name)
            self.assertIsInstance(item["allows_write"], bool)
            self.assertIsInstance(item["has_masker"], bool)
        self.assertNotIn("definition", str(permissions))
        self.assertNotIn("adapter", str(permissions))
        response = self.client.get(f"/api/rbac/roles/{self.manager.pk}/members/")
        self.assertEqual(response.json()["results"][0]["id"], self.staff.pk)
        self.assertNotIn("password", response.json()["results"][0])
        self.assertNotIn("auth_version", response.json()["results"][0])

    def test_protection_requires_delegation_revoke_and_no_physical_delete(self):
        self.enable_manager()
        self.assertEqual(submit(self.client, self.role_url + "protection/", {"protected": True}, method="put").status_code, 400)
        path = f"/api/rbac/roles/{self.manager.pk}/delegations/{self.target.pk}/"
        self.assertEqual(submit(self.client, path, {"can_assign": False, "can_edit": False}, method="put").status_code, 204)
        self.assertEqual(submit(self.client, self.role_url + "protection/", {"protected": True}, method="put").status_code, 204)
        self.assertEqual(submit(self.client, self.role_url, {}, method="delete").status_code, 405)
        self.assertTrue(Role.objects.filter(pk=self.target.pk).exists())
