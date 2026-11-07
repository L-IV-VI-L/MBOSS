"""管理动作与显式委派必须同时成立，受保护成员和敏感能力不能间接转授。"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from unittest.mock import patch

from apps.core.models import User
from apps.rbac.models import RoleDelegation, UserRole
from apps.rbac.services.authorization import (
    FieldRule, GrantRule, assign_role, create_role, replace_authorizations, set_delegation, set_role_protection, update_role,
)
from apps.rbac.services.policy import PolicyDenied, for_user
from apps.rbac.tests.test_policy import PolicyFixture


class DelegationTests(PolicyFixture):
    """管理角色受保护，普通管理员只能操作被明确委派的普通目标。"""

    def setUp(self):
        super().setUp()
        self.manager = create_role(actor=self.root, catalog=self.catalog, code="manager_fixture", name="任意管理名称")
        self.target = create_role(actor=self.root, catalog=self.catalog, code="target_fixture", name="普通目标", protected=False)
        self.other_user = User.objects.create_user("fixture_target", "Fixture!Proof42", must_change_password=False)

    def allow_manager(self, *, assign=True, edit=True):
        rules = []
        if assign:
            rules.append(GrantRule("rbac.role.action.assign", "ALL", fields=(FieldRule("rbac.role.field.members", can_write=True),)))
        if edit:
            rules.append(GrantRule("rbac.role.action.edit", "ALL", fields=tuple(
                FieldRule(f"rbac.role.field.{key}", can_write=True) for key in ("name", "description", "is_active")
            )))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, grants=tuple(rules))
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.user.pk)

    def delegate(self, *, assign=True, edit=True):
        set_delegation(actor=self.root, catalog=self.catalog, manager_role_id=self.manager.pk,
                       target_role_id=self.target.pk, can_assign=assign, can_edit=edit)

    def assign(self, target=None):
        assign_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, user_id=(target or self.other_user).pk)

    def test_management_action_without_delegation_does_not_allow_assignment(self):
        self.allow_manager()
        with self.assertRaises(PolicyDenied):
            self.assign()

    def test_delegation_without_management_action_does_not_allow_assignment(self):
        self.delegate()
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.user.pk)
        with self.assertRaises(PolicyDenied):
            self.assign()

    def test_explicit_assignment_and_metadata_edit_work_without_read_permission(self):
        self.allow_manager()
        self.delegate()
        self.assign()
        self.assertTrue(UserRole.objects.filter(role=self.target, user=self.other_user).exists())
        update_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, changes={"name": "仅改名称"})
        self.target.refresh_from_db()
        self.assertEqual(self.target.name, "仅改名称")

    def test_can_assign_does_not_imply_can_edit(self):
        self.allow_manager()
        self.delegate(edit=False)
        self.assign()
        with self.assertRaises(PolicyDenied):
            update_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, changes={"name": "拒绝"})

    def test_can_edit_does_not_imply_can_assign(self):
        self.allow_manager()
        self.delegate(assign=False)
        update_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, changes={"description": "可改说明"})
        with self.assertRaises(PolicyDenied):
            self.assign()

    def test_self_assignment_and_other_protected_manager_are_denied(self):
        self.allow_manager()
        self.delegate()
        for target in (self.user, self.root):
            with self.subTest(target=target.pk), self.assertRaises(PolicyDenied):
                self.assign(target)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.other_user.pk)
        with self.assertRaises(PolicyDenied):
            self.assign()

    def test_all_existing_members_are_checked_before_metadata_edit(self):
        self.allow_manager()
        self.delegate()
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.target.pk, user_id=self.user.pk)
        with self.assertRaises(PolicyDenied):
            update_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, changes={"is_active": True})

    def test_ordinary_role_cannot_receive_management_sensitive_action(self):
        with self.assertRaises(ValidationError):
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.target.pk,
                                   grants=(GrantRule("rbac.role.action.assign", "ALL"),))

    def test_manager_cannot_replace_authorizations_create_roles_or_change_protection(self):
        self.allow_manager()
        self.delegate()
        calls = (
            lambda: replace_authorizations(actor=self.user, catalog=self.catalog, role_id=self.target.pk, grants=()),
            lambda: create_role(actor=self.user, catalog=self.catalog, code="illegal", name="拒绝"),
            lambda: set_role_protection(actor=self.user, catalog=self.catalog, role_id=self.target.pk, protected=True),
        )
        for call in calls:
            with self.assertRaises(PermissionDenied):
                call()

    def test_protection_flag_cannot_be_changed_through_metadata(self):
        self.allow_manager()
        self.delegate()
        with self.assertRaises(PolicyDenied):
            update_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, changes={"is_protected": True})

    def test_revoke_delegation_is_effective_immediately(self):
        self.allow_manager()
        self.delegate()
        self.assign()
        self.delegate(assign=False, edit=False)
        with self.assertRaises(PolicyDenied):
            assign_role(actor=self.user, catalog=self.catalog, role_id=self.target.pk, user_id=self.other_user.pk, remove=True)

    def test_changing_delegated_target_to_protected_requires_revoke_first(self):
        self.allow_manager()
        self.delegate()
        with self.assertRaises(ValidationError):
            set_role_protection(actor=self.root, catalog=self.catalog, role_id=self.target.pk, protected=True)
        self.delegate(assign=False, edit=False)
        set_role_protection(actor=self.root, catalog=self.catalog, role_id=self.target.pk, protected=True)
        with self.assertRaises(PolicyDenied):
            self.assign()

    def test_bad_replacement_preserves_existing_authorizations(self):
        self.configure(self.rule())
        with self.assertRaises(PolicyDenied):
            self.configure(GrantRule(f"fixture.record.action.view", "DEPT", fields=(FieldRule("fixture.detail.field.amount", "PLAIN"),)))
        self.assertEqual(self.ids(), {self.local.pk})

    def test_role_membership_revocation_is_current_without_reusing_session_snapshot(self):
        self.configure(self.rule())
        context = for_user(self.user, catalog=self.catalog)
        context.require_object("fixture.record", "view", self.local)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.role.pk, user_id=self.user.pk, remove=True)
        with self.assertRaises(PolicyDenied):
            context.require_object("fixture.record", "view", self.local)

    def test_authorization_audit_failure_preserves_old_grants(self):
        self.configure(self.rule())
        with patch("apps.rbac.services.authorization.record_change", side_effect=DatabaseError("测试审计故障")), self.assertRaises(DatabaseError):
            self.configure()
        self.assertEqual(self.ids(), {self.local.pk})
