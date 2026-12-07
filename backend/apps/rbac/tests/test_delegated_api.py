"""真实 Session 验证独立读取权、委派目标、字段范围与保护账号过滤。"""

from dataclasses import replace

from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.org.models import Department
from apps.rbac.declaration import MODULE
from apps.rbac.models import Grant, Role
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations, set_delegation
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.declarations import build_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class DelegatedReadTests(TestCase):
    """所有账号与授权只存在于隔离测试库，接口不使用超级清单作为候选来源。"""

    def setUp(self):
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog)
        self.root = User.objects.create_superuser('delegated_root', PASSWORD, must_change_password=False)
        self.a = Department.objects.create(code='delegated_a', name='甲')
        self.b = Department.objects.create(code='delegated_b', name='乙')
        self.staff = User.objects.create_user('delegated_staff', PASSWORD, department=self.a, must_change_password=False)
        self.local = User.objects.create_user('delegated_local', PASSWORD, department=self.a, display_name='甲成员')
        self.outside = User.objects.create_user('delegated_outside', PASSWORD, department=self.b, display_name='乙成员')
        self.manager = create_role(actor=self.root, catalog=self.catalog, code='delegated_manager', name='任意名称')
        self.target = create_role(actor=self.root, catalog=self.catalog, code='delegated_target', name='被委派角色', protected=False)
        self.other = create_role(actor=self.root, catalog=self.catalog, code='delegated_other', name='无权角色', protected=False)
        set_module_enabled('rbac', True, actor=self.root, catalog=self.catalog)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.staff.pk)
        self.delegate()
        self.configure()
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.staff.username).status_code, 200)
        self.url = f'/api/rbac/delegated-roles/{self.target.pk}/'

    def delegate(self, assign=True, edit=True):
        """两种委派可独立撤销，写服务维护关联而非测试直接写授权表。"""
        set_delegation(actor=self.root, catalog=self.catalog, manager_role_id=self.manager.pk,
                       target_role_id=self.target.pk, can_assign=assign, can_edit=edit)

    def configure(self, *, role_view=True, member_view=True, scope='DEPT', write=True, names=True, menus=()):
        """读取字段与写字段分别声明，便于验证写入不能隐含读取。"""
        rules = []
        if role_view:
            fields = tuple(FieldRule(f'rbac.role.field.{key}', 'PLAIN') for key in ('name', 'description', 'is_active')) if names else ()
            rules.append(GrantRule('rbac.role.action.view', 'ALL', fields=fields))
        if member_view:
            fields = tuple(FieldRule(f'rbac.member.field.{key}', 'PLAIN') for key in ('username', 'display_name', 'is_active')) if names else ()
            rules.append(GrantRule('rbac.member.action.view', scope, fields=fields))
        if write:
            rules.extend((GrantRule('rbac.role.action.assign', 'ALL', fields=(FieldRule('rbac.role.field.members', can_write=True),)),
                          GrantRule('rbac.role.action.edit', 'ALL', fields=(FieldRule('rbac.role.field.name', can_write=True),))))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, grants=tuple(rules), menus=menus)

    def rows(self, suffix='candidates/'):
        response = self.client.get(self.url + suffix)
        self.assertEqual(response.status_code, 200)
        return response.json()['results']

    def test_list_count_filters_unassigned_and_protected_before_paging(self):
        response = self.client.get('/api/rbac/delegated-roles/?page_size=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        row = response.json()['results'][0]
        self.assertEqual(row['id'], self.target.pk)
        self.assertEqual(row['editable_fields'], ['name'])
        self.assertTrue(row['can_assign'])
        self.assertNotIn('code', row)
        self.assertNotIn('is_protected', row)

    def test_write_and_menu_do_not_grant_read(self):
        self.configure(role_view=False, menus=('rbac.role.menu.delegated',))
        self.assertEqual(self.client.get('/api/rbac/menus/').json()['menus'][0]['path'], '/delegated-roles')
        for path in ('/api/rbac/delegated-roles/', self.url, self.url + 'candidates/'):
            self.assertEqual(self.client.get(path).status_code, 403)
        response = submit(self.client, f'/api/rbac/roles/{self.target.pk}/', {'name': '仍可盲写'}, method='patch')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b'')

    def test_read_does_not_grant_write(self):
        self.configure(write=False)
        row = self.client.get(self.url).json()
        self.assertEqual(row['editable_fields'], [])
        self.assertFalse(row['can_assign'])
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(submit(self.client, f'/api/rbac/roles/{self.target.pk}/', {'name': '拒绝'}, method='patch').status_code, 403)

    def test_super_lists_remain_closed_with_new_read_grants(self):
        for path in ('/api/core/accounts/', '/api/rbac/roles/', '/api/rbac/permissions/', '/api/org/departments/',
                     f'/api/rbac/roles/{self.target.pk}/members/', f'/api/rbac/roles/{self.target.pk}/authorizations/'):
            self.assertEqual(self.client.get(path).status_code, 403)

    def test_unknown_unassigned_and_protected_details_have_same_denial(self):
        bodies = []
        for pk in (self.other.pk, self.manager.pk, 999999):
            response = self.client.get(f'/api/rbac/delegated-roles/{pk}/')
            self.assertEqual(response.status_code, 403)
            bodies.append(response.json())
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[1], bodies[2])

    def test_missing_role_or_member_read_fields_are_omitted(self):
        self.configure(names=False)
        self.assertNotIn('name', self.client.get(self.url).json())
        self.assertEqual(self.rows(), [{'id': self.local.pk}])

    def test_metadata_delegation_does_not_expose_members(self):
        self.delegate(assign=False)
        self.assertFalse(self.client.get(self.url).json()['can_view_members'])
        for suffix in ('members/', 'candidates/'):
            self.assertEqual(self.client.get(self.url + suffix).status_code, 403)

    def test_member_read_grant_is_required_separately(self):
        self.configure(member_view=False)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get(self.url + 'candidates/').status_code, 403)

    def test_batch_members_rechecks_department_protection_and_delegation(self):
        url = f'/api/rbac/roles/{self.target.pk}/members/batch/'
        def change(*ids):
            return submit(self.client, url, {'operation':'add', 'user_ids':list(ids)})
        for restricted in (self.outside, self.staff, self.root):
            self.assertEqual(change(self.local.pk, restricted.pk).status_code, 403)
            self.assertFalse(self.target.users.exists())
        self.assertEqual(change(self.local.pk).json(), {'changed':1})
        self.delegate(assign=False)
        self.assertEqual(change(self.local.pk).status_code, 403)

    def test_candidate_scope_is_applied_before_count(self):
        response = self.client.get(self.url + 'candidates/?page_size=1')
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['results'][0]['id'], self.local.pk)
        self.assertNotIn(str(self.outside.username), response.content.decode())

    def test_cross_role_read_fields_do_not_leak_outside_department(self):
        extra = create_role(actor=self.root, catalog=self.catalog, code='delegated_extra', name='额外读取')
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=extra.pk,
                               grants=(GrantRule('rbac.member.action.view', 'ALL'),))
        assign_role(actor=self.root, catalog=self.catalog, role_id=extra.pk, user_id=self.staff.pk)
        rows = {row['id']: row for row in self.rows()}
        self.assertEqual(rows[self.local.pk]['display_name'], '甲成员')
        self.assertEqual(rows[self.outside.pk], {'id': self.outside.pk})

    def test_masked_without_masker_cannot_leak_account_name(self):
        extra = create_role(actor=self.root, catalog=self.catalog, code='delegated_masked', name='脱敏读取')
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=extra.pk,
                               grants=(GrantRule('rbac.member.action.view', 'ALL', fields=(FieldRule('rbac.member.field.username', 'MASKED'),)),))
        assign_role(actor=self.root, catalog=self.catalog, role_id=extra.pk, user_id=self.staff.pk)
        self.assertEqual({row['id']: row for row in self.rows()}[self.outside.pk], {'id': self.outside.pk})

    def test_custom_empty_and_invalid_department_do_not_become_all(self):
        self.configure(scope='CUSTOM')
        self.assertEqual(self.client.get(self.url + 'candidates/').status_code, 403)
        self.configure()
        Department.objects.filter(pk=self.a.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url + 'candidates/').status_code, 403)

    def test_child_scope_excludes_descendants_of_inactive_node(self):
        child = Department.objects.create(code='delegated_child', name='下级', parent=self.a)
        User.objects.filter(pk=self.outside.pk).update(department=child)
        self.configure(scope='DEPT_AND_CHILD')
        self.assertEqual(len(self.rows()), 2)
        Department.objects.filter(pk=child.pk).update(is_active=False)
        self.assertEqual(len(self.rows()), 1)

    def test_self_super_and_inactive_protected_members_are_excluded(self):
        self.configure(scope='ALL')
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.outside.pk)
        protection = create_role(actor=self.root, catalog=self.catalog, code='delegated_protected', name='停用保护')
        assign_role(actor=self.root, catalog=self.catalog, role_id=protection.pk, user_id=self.local.pk)
        Role.objects.filter(pk=protection.pk).update(is_active=False)
        self.assertEqual(self.rows(), [])

    def test_existing_and_inactive_accounts_only_appear_as_members(self):
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.target.pk, user_id=self.local.pk)
        User.objects.filter(pk=self.local.pk).update(is_active=False)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.rows('members/')[0]['is_active'])
        response = submit(self.client, f'/api/rbac/roles/{self.target.pk}/members/{self.local.pk}/', {}, method='delete')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.rows('members/'), [])

    def test_inactive_target_has_no_candidates_but_metadata_remains_readable(self):
        Role.objects.filter(pk=self.target.pk).update(is_active=False)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.client.get(self.url).json()['is_active'])

    def test_revoke_delegation_clears_list_and_denies_old_detail(self):
        self.delegate(False, False)
        self.assertEqual(self.client.get('/api/rbac/delegated-roles/').json()['count'], 0)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_revoking_view_grant_applies_to_existing_session(self):
        self.configure(role_view=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_disabling_module_or_manager_role_revokes_read(self):
        Role.objects.filter(pk=self.manager.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        Role.objects.filter(pk=self.manager.pk).update(is_active=True)
        set_module_enabled('rbac', False, actor=self.root, catalog=self.catalog)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_unsafe_queries_and_mutation_on_read_endpoint_are_rejected(self):
        for query in ('search=delegated', 'ordering=username', 'page=1&page=2', 'page_size=101'):
            self.assertEqual(self.client.get(self.url + 'candidates/?' + query).status_code, 400)
        self.assertEqual(submit(self.client, self.url, {'name': '拒绝'}, method='patch').status_code, 405)

    def test_protected_member_blocks_metadata_capability_and_write(self):
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.target.pk, user_id=self.staff.pk)
        self.assertEqual(self.client.get(self.url).json()['editable_fields'], [])
        self.assertEqual(submit(self.client, f'/api/rbac/roles/{self.target.pk}/', {'name': '拒绝'}, method='patch').status_code, 403)

    def test_anonymous_and_forced_password_change_cannot_read(self):
        self.assertEqual(Client().get(self.url).status_code, 401)
        User.objects.filter(pk=self.staff.pk).update(must_change_password=True)
        self.assertEqual(self.client.get(self.url).status_code, 403)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class DelegatedCatalogUpgradeTests(TestCase):
    """增加目录不会把旧的盲写 Grant 自动变成读取或菜单授权。"""

    def test_additive_sync_preserves_write_grants_without_auto_read(self):
        old_role = replace(MODULE.resources[0], actions=tuple(a for a in MODULE.resources[0].actions if a.key != 'view'), menus=())
        old_catalog = build_catalog((replace(MODULE, resources=(old_role,)),))
        synchronize_catalog(old_catalog)
        root = User.objects.create_superuser('upgrade_root', PASSWORD, must_change_password=False)
        role = create_role(actor=root, catalog=old_catalog, code='upgrade_role', name='旧写入')
        replace_authorizations(actor=root, catalog=old_catalog, role_id=role.pk, grants=(GrantRule('rbac.role.action.edit', 'ALL'),))
        before = set(Grant.objects.values_list('id', 'permission__code'))
        synchronize_catalog(get_catalog())
        self.assertEqual(set(Grant.objects.values_list('id', 'permission__code')), before)
        self.assertFalse(role.rolemenu_set.exists())
