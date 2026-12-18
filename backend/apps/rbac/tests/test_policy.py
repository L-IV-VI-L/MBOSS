"""统一范围与字段反例，用虚构归属证明工资接入注意事项而不实现工资公式。"""

from dataclasses import replace
from django.db import DatabaseError
from django.db.models import Q
from django.test import override_settings
from unittest.mock import patch

from apps.core.models import User
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.rbac.models import Grant, GrantField, Module, Permission, Role, UserRole
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.declarations import Ownership, build_catalog
from apps.rbac.services.operations import UpdateItem, update_many
from apps.rbac.services.policy import PolicyDenied, for_user
from apps.rbac.tests.policy_resources import DECLARATIONS, ResourceTestCase, TestRecord
from kit.money import d


FAST = ["django.contrib.auth.hashers.MD5PasswordHasher"]
RESOURCE = "fixture.record"


@override_settings(PASSWORD_HASHERS=FAST)
class PolicyFixture(ResourceTestCase):
    """每次使用读取当前角色/模块/部门，字段合并必须以对象覆盖为前提。"""

    def setUp(self):
        self.catalog = build_catalog(DECLARATIONS)
        synchronize_catalog(self.catalog)
        self.root = User.objects.create_superuser("fixture_root", "Fixture!Proof42", must_change_password=False)
        for code in ("fixture", "rbac"):
            set_module_enabled(code, True, actor=self.root, catalog=self.catalog)
        self.a = Department.objects.create(code="a", name="甲部门")
        self.child = Department.objects.create(code="a_child", name="甲下级", parent=self.a)
        self.b = Department.objects.create(code="b", name="乙部门")
        self.off = Department.objects.create(code="off", name="停用节点", parent=self.a, is_active=False)
        self.below_off = Department.objects.create(code="below_off", name="停用下级", parent=self.off)
        self.user = User.objects.create_user("fixture_reader", "Fixture!Proof42", department=self.a, must_change_password=False)
        self.role = create_role(actor=self.root, catalog=self.catalog, code="fixture_business", name="任意显示名称")
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.role.pk, user_id=self.user.pk)
        self.local = self.record(self.a.pk, owner=self.user.pk, label="本部门")
        self.child_record = self.record(self.child.pk, label="下级")
        self.outside = self.record(self.b.pk, label="历史属于乙", employee=self.user.pk)
        self.owned_outside = self.record(self.b.pk, owner=self.user.pk, label="显式本人")
        self.blocked = self.record(self.below_off.pk, label="无效链")
        self.context = for_user(self.user, catalog=self.catalog)

    def record(self, department, *, owner=None, label="测试", employee=None):
        return TestRecord.objects.create(department_id=department, owner_user_id=owner, employee_id=employee,
                                         project_id=7, label=label, amount=d("2468.13"), tax=d("17.25"))

    def configure(self, *rules, role=None, menus=()):
        """只走受保护写服务，测试不通过字段名或角色中文名给予额外能力。"""
        return replace_authorizations(actor=self.root, catalog=self.catalog, role_id=(role or self.role).pk,
                                      grants=tuple(rules), menus=menus)

    def rule(self, action="view", scope="DEPT", *, fields=(), departments=()):
        return GrantRule(f"{RESOURCE}.action.{action}", scope, departments, fields)

    def field(self, key="amount", read="HIDDEN", write=False):
        return FieldRule(f"{RESOURCE}.field.{key}", read, write)

    def ids(self, context=None, action="view"):
        return set((context or self.context).scope(RESOURCE, action).filter(TestRecord.objects.all()).values_list("pk", flat=True))


class PolicyTests(PolicyFixture):
    """对统一策略执行范围、字段、状态与事务反例。"""

    def test_default_and_superuser_have_no_business_grants(self):
        for context in (self.context, for_user(self.root, catalog=self.catalog)):
            self.assertEqual(self.ids(context), set())
            with self.assertRaises(PolicyDenied):
                context.require_object(RESOURCE, "view", self.local)

    def test_business_roles_do_not_create_access_even_if_employee_id_matches(self):
        self.outside.business_roles = ("主播", "运营")
        before = (Grant.objects.count(), UserRole.objects.count())
        with self.assertRaises(PolicyDenied):
            self.context.require_object(RESOURCE, "view", self.outside)
        self.assertEqual(before, (Grant.objects.count(), UserRole.objects.count()))

    def test_dept_and_descendants_respect_effective_chain(self):
        self.configure(self.rule(scope="DEPT_AND_CHILD"))
        self.assertEqual(self.ids(), {self.local.pk, self.child_record.pk})
        self.a.is_active = False
        self.a.save()
        self.assertEqual(self.ids(), set())

    def test_custom_is_exact_and_empty_custom_never_becomes_all(self):
        self.configure(self.rule(scope="CUSTOM", departments=(self.a.pk,)))
        self.assertEqual(self.ids(), {self.local.pk})
        self.configure(self.rule(scope="CUSTOM"))
        self.assertEqual(self.ids(), set())

    def test_self_requires_explicit_account_mapping(self):
        self.configure(self.rule(scope="SELF"))
        self.assertEqual(self.ids(), {self.local.pk, self.owned_outside.pk})
        with self.assertRaises(PolicyDenied):
            self.context.require_object(RESOURCE, "view", self.outside)

    def test_missing_department_does_not_expand_and_self_still_works(self):
        self.user.department = None
        self.user.save()
        self.configure(self.rule())
        self.assertEqual(self.ids(), set())
        self.configure(self.rule(scope="SELF"))
        self.assertEqual(self.ids(), {self.local.pk, self.owned_outside.pk})

    def test_historical_department_is_not_replaced_by_employee_current_department(self):
        self.configure(self.rule())
        with self.assertRaises(PolicyDenied):
            self.context.require_object(RESOURCE, "view", self.outside)
        self.assertNotIn(self.outside.pk, self.ids())

    def test_unknown_project_scope_and_project_filter_do_not_authorize(self):
        with self.assertRaises(PolicyDenied):
            self.configure(self.rule(scope="PROJECT"))
        self.configure(self.rule())
        queryset = self.context.scope(RESOURCE, "view").filter(TestRecord.objects.all()).filter(project_id=7)
        self.assertEqual(set(queryset.values_list("pk", flat=True)), {self.local.pk})

    def test_query_range_and_object_check_match_for_each_record(self):
        self.configure(self.rule())
        ids = self.ids()
        for record in TestRecord.objects.all():
            if record.pk in ids:
                self.context.require_object(RESOURCE, "view", record)
            else:
                with self.assertRaises(PolicyDenied):
                    self.context.require_object(RESOURCE, "view", record)

    def test_scopes_cannot_filter_wrong_model_or_already_paginated_query(self):
        self.configure(self.rule(scope="ALL"))
        for queryset in (User.objects.all(), TestRecord.objects.all()[:1], TestRecord.objects.values("amount"), TestRecord.objects.using("unregistered_database")):
            with self.subTest(query=queryset.model), self.assertRaises(PolicyDenied):
                self.context.scope(RESOURCE, "view").filter(queryset)

    def test_adapter_returning_unrestricted_q_is_rejected_for_dept_scope(self):
        self.configure(self.rule())
        module = DECLARATIONS[0]
        resource = module.resources[0]
        broken = replace(resource, adapter=replace(resource.adapter, department_filter=lambda ids: Q()))
        catalog = build_catalog((replace(module, resources=(broken, module.resources[1])), DECLARATIONS[1]))
        with self.assertRaises(PolicyDenied):
            for_user(self.user, catalog=catalog).scope(RESOURCE, "view").filter(TestRecord.objects.all())

    def test_creation_cannot_reuse_read_only_action(self):
        self.configure(self.rule(scope="ALL"))
        with self.assertRaises(PolicyDenied):
            self.context.require_create(RESOURCE, {"department_id": self.a.pk}, action="view")

    def test_foreign_and_missing_id_use_identical_denial(self):
        self.configure(self.rule())
        messages = []
        for pk in (self.outside.pk, 99999999):
            with self.assertRaises(PolicyDenied) as caught:
                self.context.scope(RESOURCE, "view").get(TestRecord.objects.all(), pk)
            messages.append(str(caught.exception))
        self.assertEqual(*messages)

    def test_global_view_does_not_expand_local_update(self):
        self.configure(self.rule(scope="ALL"), self.rule("update", fields=(self.field(write=True),)))
        self.context.require_write_fields(RESOURCE, "update", self.local, {"amount"})
        with self.assertRaises(PolicyDenied):
            self.context.require_write_fields(RESOURCE, "update", self.outside, {"amount"})

    def test_global_hidden_and_local_plain_only_reveal_local_record(self):
        self.configure(self.rule(scope="ALL"), self.rule(fields=(self.field(read="PLAIN"),)))
        self.assertEqual(self.context.read_fields(RESOURCE, "view", self.local)["amount"], "PLAIN")
        self.assertEqual(self.context.read_fields(RESOURCE, "view", self.outside)["amount"], "HIDDEN")

    def test_page_projection_keeps_record_scope_and_drops_state_after_error(self):
        """同页的全局隐藏、本部门明文和本部门写权各自生效，失败退出后仍能即时撤权。"""
        from apps.infra.api.pagination import report_snapshot
        self.configure(self.rule(scope="ALL"), self.rule(fields=(self.field(read="PLAIN"),)),
                       self.rule("update", fields=(self.field(write=True),)))
        with self.assertRaisesRegex(RuntimeError, "终止本页"):
            with report_snapshot(), self.context.list_projection():
                self.assertEqual(self.context.read_fields(RESOURCE, "view", self.local)["amount"], "PLAIN")
                self.assertEqual(self.context.read_fields(RESOURCE, "view", self.outside)["amount"], "HIDDEN")
                self.assertEqual(self.context.object_write_fields(RESOURCE, "update", self.local, ["amount"]), ["amount"])
                with self.assertRaises(PolicyDenied):
                    self.context.object_write_fields(RESOURCE, "update", self.outside, ["amount"])
                raise RuntimeError("终止本页")
        self.configure()
        with self.assertRaises(PolicyDenied):
            self.context.read_fields(RESOURCE, "view", self.local)

    def test_plain_read_does_not_grant_write_and_write_does_not_grant_read(self):
        self.configure(self.rule(fields=(self.field(read="PLAIN"),)), self.rule("update", fields=(self.field(write=True),)))
        self.context.require_write_fields(RESOURCE, "update", self.local, {"amount"})
        self.assertEqual(self.context.read_fields(RESOURCE, "update", self.local)["amount"], "HIDDEN")
        with self.assertRaises(PolicyDenied):
            self.context.require_write_fields(RESOURCE, "view", self.local, {"amount"})

    def test_project_omits_unknown_internal_and_hidden_fields(self):
        self.configure(self.rule())
        value = self.context.project(RESOURCE, "view", self.local, {"id": self.local.pk, "amount": self.local.amount, "internal": "hidden", "unknown": "hidden"})
        self.assertEqual(value, {"id": self.local.pk})

    def test_masking_is_backend_side_and_missing_masker_hides(self):
        self.configure(self.rule(fields=(self.field(read="MASKED"), self.field("tax", read="MASKED"))))
        value = self.context.project(RESOURCE, "view", self.local, {"amount": self.local.amount, "tax": self.local.tax})
        self.assertEqual(value, {"amount": "***"})

    def test_unprotected_role_cannot_be_given_sensitive_plain_or_write(self):
        ordinary = create_role(actor=self.root, catalog=self.catalog, code="ordinary_fixture", name="普通", protected=False)
        for rule in (self.rule(fields=(self.field(read="PLAIN"),)), self.rule("update", fields=(self.field(write=True),))):
            with self.subTest(rule=rule), self.assertRaises(PolicyDenied):
                self.configure(rule, role=ordinary)

    def test_corrupt_ordinary_role_field_definition_does_not_expose_plaintext(self):
        ordinary = Role.objects.create(code="corrupt_fixture", name="普通", is_protected=False)
        UserRole.objects.create(user=self.user, role=ordinary)
        grant = Grant.objects.create(role=ordinary, permission=Permission.objects.get(code=f"{RESOURCE}.action.view"), scope="ALL")
        GrantField.objects.create(grant=grant, permission=Permission.objects.get(code=f"{RESOURCE}.field.amount"), read_state="PLAIN")
        self.assertEqual(self.context.read_fields(RESOURCE, "view", self.local)["amount"], "HIDDEN")

    def test_export_download_and_business_actions_do_not_borrow_view(self):
        self.configure(self.rule(scope="ALL", fields=(self.field(read="PLAIN"),)))
        for action in ("export", "download", "calculate", "adjust", "review", "close"):
            with self.subTest(action=action), self.assertRaises(PolicyDenied):
                self.context.require_object(RESOURCE, action, self.local)

    def test_export_uses_its_own_field_policy(self):
        self.configure(self.rule(scope="ALL", fields=(self.field(read="PLAIN"),)), self.rule("export", scope="ALL"))
        self.assertEqual(self.context.read_fields(RESOURCE, "export", self.local)["amount"], "HIDDEN")

    def test_parent_access_does_not_authorize_child_resource_or_nested_output(self):
        self.configure(self.rule(scope="ALL"))
        with self.assertRaises(PolicyDenied):
            self.context.require_object("fixture.detail", "view", self.local)
        with self.assertRaises(PolicyDenied):
            self.context.project(RESOURCE, "view", self.local, {"label": {"amount": "private"}})

    def test_hidden_fields_cannot_filter_sort_or_aggregate(self):
        self.configure(self.rule(scope="ALL"), self.rule(fields=(self.field(read="PLAIN"),)))
        with self.assertRaises(PolicyDenied):
            self.context.require_query_fields(RESOURCE, "view", {"amount"})
        self.context.require_query_fields(RESOURCE, "view", {"label"})

    def test_hidden_grant_does_not_veto_plain_grant_covering_same_scope(self):
        other = create_role(actor=self.root, catalog=self.catalog, code="plain_fixture", name="另一显示名")
        assign_role(actor=self.root, catalog=self.catalog, role_id=other.pk, user_id=self.user.pk)
        self.configure(self.rule())
        self.configure(self.rule(fields=(self.field(read="PLAIN"),)), role=other)
        self.context.require_query_fields(RESOURCE, "view", {"amount"})

    def test_create_and_reassignment_validate_target_range_and_write_fields(self):
        self.configure(self.rule("create", fields=(self.field("department_id", write=True),)),
                       self.rule("update", fields=(self.field("department_id", write=True),)))
        self.context.require_create(RESOURCE, {"department_id": self.a.pk})
        with self.assertRaises(PolicyDenied):
            self.context.require_create(RESOURCE, {"department_id": self.b.pk})
        with self.assertRaises(PolicyDenied):
            self.context.require_update(RESOURCE, "update", self.local, {"department_id": self.b.pk})
        with self.assertRaises(PolicyDenied):
            self.context.require_update(RESOURCE, "update", self.local, {"amount": self.local.amount})

    def test_revocation_role_disable_department_move_and_module_close_are_current(self):
        self.configure(self.rule())
        self.assertIn(self.local.pk, self.ids())
        User.objects.filter(pk=self.user.pk).update(department=self.b)
        self.assertNotIn(self.local.pk, self.ids())
        self.role.is_active = False
        self.role.save()
        self.assertEqual(self.ids(), set())
        self.role.is_active = True
        self.role.save()
        self.configure()
        self.assertEqual(self.ids(), set())
        self.configure(self.rule(scope="ALL"))
        set_module_enabled("fixture", False, actor=self.root, catalog=self.catalog)
        with self.assertRaises(PolicyDenied):
            self.ids()

    def test_account_disabled_or_old_version_rejects_same_context(self):
        self.configure(self.rule())
        User.objects.filter(pk=self.user.pk).update(auth_version=2)
        with self.assertRaises(PolicyDenied):
            self.ids()

    def test_sensitive_read_is_audited_without_plaintext_and_fails_closed(self):
        self.configure(self.rule(fields=(self.field(read="PLAIN"),)))
        self.context.project(RESOURCE, "view", self.local, {"amount": self.local.amount})
        self.assertTrue(AuditLog.objects.filter(action="policy.read").exists())
        self.assertNotIn("2468.13", str(list(AuditLog.objects.values("detail"))))
        with patch("apps.infra.services.authorization_audit.record_read", side_effect=DatabaseError("测试审计失败")), self.assertRaises(DatabaseError):
            self.context.project(RESOURCE, "view", self.local, {"amount": self.local.amount})

    def run_batch(self, items, *, actor=None, state_guard=None):
        def validate(record, values):
            return dict(values)

        def apply(record, values):
            for key, value in values.items():
                setattr(record, key, value)
            record.save()

        return update_many(actor=actor or self.user, catalog=self.catalog, resource=RESOURCE, action="update",
                           queryset=TestRecord.objects.all(), items=items, validate=validate,
                           state_guard=state_guard or (lambda record, values: record.status != "closed"), apply=apply)

    def test_batch_mixed_scope_or_unauthorized_field_rolls_back_every_record(self):
        self.configure(self.rule("update", fields=(self.field(write=True),)))
        for items in (
            (UpdateItem(self.local.pk, {"amount": d("2")}), UpdateItem(self.outside.pk, {"amount": d("3")})),
            (UpdateItem(self.local.pk, {"amount": d("2"), "tax": d("3")}),),
        ):
            with self.subTest(items=items), self.assertRaises(PolicyDenied):
                self.run_batch(items)
            self.local.refresh_from_db()
            self.assertEqual(self.local.amount, d("2468.13"))

    def test_hr_and_tax_editor_only_write_their_explicit_fields(self):
        self.configure(self.rule("update", fields=(self.field("tax", write=True),)))
        self.run_batch((UpdateItem(self.local.pk, {"tax": d("25")}),))
        with self.assertRaises(PolicyDenied):
            self.run_batch((UpdateItem(self.local.pk, {"amount": d("1")}),))
        self.local.refresh_from_db()
        self.assertEqual(self.local.tax, d("25"))
        self.assertEqual(self.local.amount, d("2468.13"))

    def test_sealed_state_is_not_bypassed_by_all_or_superuser(self):
        self.configure(self.rule("update", scope="ALL", fields=(self.field(write=True),)))
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.role.pk, user_id=self.root.pk)
        self.local.status = "closed"
        self.local.save()
        for actor in (self.user, self.root):
            with self.subTest(actor=actor.pk), self.assertRaises(PolicyDenied):
                self.run_batch((UpdateItem(self.local.pk, {"amount": d("2")}),), actor=actor)

    def test_batch_audit_failure_rolls_back_business_write(self):
        self.configure(self.rule("update", fields=(self.field(write=True),)))
        with patch("apps.rbac.services.operations.record_change", side_effect=DatabaseError("测试审计故障")), self.assertRaises(DatabaseError):
            self.run_batch((UpdateItem(self.local.pk, {"amount": d("2")}),))
        self.local.refresh_from_db()
        self.assertEqual(self.local.amount, d("2468.13"))
