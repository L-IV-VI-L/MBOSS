"""真实 Session 验证字典生命周期、审计字段边界及失败回滚，不连接开发业务库。"""

from unittest.mock import patch
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog, Dictionary, DictionaryItem
from apps.rbac.models import Role
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class DictionaryAuditTests(TestCase):
    """敏感能力由受保护角色显式授予，超级身份也按同一资源策略检查。"""

    def setUp(self):
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog)
        self.root = User.objects.create_superuser('infra_root', PASSWORD, must_change_password=False)
        self.staff = User.objects.create_user('infra_staff', PASSWORD, must_change_password=False)
        self.manager = create_role(actor=self.root, catalog=self.catalog, code='infra_manager', name='维护员')
        set_module_enabled('infra', True, actor=self.root, catalog=self.catalog)
        assign_role(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, user_id=self.staff.pk)
        self.configure()
        self.dictionary = Dictionary.objects.create(code='channel', name='渠道')
        self.item = DictionaryItem.objects.create(dictionary=self.dictionary, code='online', name='线上')
        self.event = AuditLog.objects.create(actor=self.staff, actor_label='敏感人员快照', action='fixture.event',
                                             resource_code='fixture.record', target_id='99', request_id='internal-request',
                                             detail={'secret': 'never-return-this'})
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.staff.username).status_code, 200)
        self.url = '/api/infra/dictionaries/'
        self.detail = f'{self.url}{self.dictionary.pk}/'
        self.items = self.detail + 'items/'

    def configure(self, *, view=True, write=True, child=True, audit=True, audit_fields=True, masked=False):
        """构造独立动作字段，方便撤销任一能力而不使用超级读取绕过。"""
        grants = []
        for resource in ('dictionary', 'dictionary_item') if child else ('dictionary',):
            fields = ('code', 'name', 'description', 'sort_order', 'is_active')
            if view:
                grants.append(GrantRule(f'infra.{resource}.action.view', 'ALL', fields=tuple(FieldRule(f'infra.{resource}.field.{key}', 'PLAIN') for key in fields)))
            if write:
                for action in ('create', 'update'):
                    grants.append(GrantRule(f'infra.{resource}.action.{action}', 'ALL', fields=tuple(FieldRule(f'infra.{resource}.field.{key}', can_write=True) for key in fields)))
        if audit:
            fields = tuple(FieldRule(f'infra.audit.field.{key}', 'MASKED' if masked and key == 'actor_label' else 'PLAIN') for key in ('action', 'resource_code', 'target_id', 'actor_label')) if audit_fields else ()
            grants.append(GrantRule('infra.audit.action.view', 'ALL', fields=fields))
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, grants=tuple(grants),
                               menus=('infra.dictionary.menu.manage', 'infra.audit.menu.list'))

    def write(self, method, path, data):
        return submit(self.client, path, data, method=method)

    def test_superuser_has_no_implicit_resource_read(self):
        client = Client(enforce_csrf_checks=True)
        sign_in(client, self.root.username)
        for path in (self.url, '/api/infra/audit/'):
            self.assertEqual(client.get(path).status_code, 403)

    def test_menu_does_not_grant_action(self):
        self.configure(view=False, write=False, audit=False)
        self.assertEqual(len(self.client.get('/api/rbac/menus/').json()['menus']), 2)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get('/api/infra/audit/').status_code, 403)

    def test_create_update_and_safe_audit(self):
        response = self.write('post', self.url, {'code': 'status', 'name': '状态'})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b'')
        row = Dictionary.objects.get(code='status')
        self.assertEqual(self.write('patch', f'{self.url}{row.pk}/', {'name': '新状态', 'sort_order': 3}).status_code, 204)
        event = AuditLog.objects.filter(action='dictionary.update', target_id=str(row.pk)).get()
        self.assertEqual(event.detail, {'count': 1})
        self.assertNotIn('新状态', str(event.detail))

    def test_write_does_not_grant_read(self):
        self.configure(view=False)
        self.assertEqual(self.write('post', self.url, {'code': 'write_only', 'name': '不可读'}).status_code, 204)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_read_does_not_grant_write(self):
        self.configure(write=False)
        data = self.client.get(self.url).json()
        self.assertEqual(data['create_fields'], [])
        self.assertEqual(data['results'][0]['editable_fields'], [])
        self.assertEqual(self.write('patch', self.detail, {'name': '越权'}).status_code, 403)

    def test_parent_read_does_not_grant_child(self):
        self.configure(child=False)
        self.assertEqual(self.client.get(self.items).status_code, 403)
        self.assertEqual(self.write('post', self.items, {'code': 'new', 'name': '新'}).status_code, 403)

    def test_child_write_requires_parent_view(self):
        self.configure(view=False)
        self.assertEqual(self.write('post', self.items, {'code': 'new', 'name': '新'}).status_code, 403)

    def test_codes_and_parent_are_immutable(self):
        for path, values in ((self.detail, {'code': 'renamed'}), (self.items + f'{self.item.pk}/', {'dictionary_id': self.dictionary.pk}), (self.detail, {'detail': {'x': 1}})):
            self.assertEqual(self.write('patch', path, values).status_code, 400)
        self.dictionary.refresh_from_db()
        self.assertEqual(self.dictionary.code, 'channel')

    def test_duplicate_codes_and_invalid_values_are_safe(self):
        for values in ({'code': 'channel', 'name': '重复'}, {'code': 'Bad-code', 'name': '错误'}, {'code': 'valid', 'name': ''}, {'code': 'valid', 'name': '值', 'sort_order': -1}):
            self.assertEqual(self.write('post', self.url, values).status_code, 400)
        self.assertEqual(self.write('post', self.items, {'code': 'online', 'name': '重复'}).status_code, 400)

    def test_disabled_parent_blocks_child_write_and_can_restore(self):
        self.assertEqual(self.write('patch', self.detail, {'is_active': False}).status_code, 204)
        self.assertEqual(self.client.get(self.items).json()['create_fields'], [])
        self.assertEqual(self.write('post', self.items, {'code': 'new', 'name': '新'}).status_code, 403)
        self.assertEqual(self.write('patch', self.items + f'{self.item.pk}/', {'name': '新'}).status_code, 403)
        self.assertEqual(self.write('patch', self.detail, {'is_active': True}).status_code, 204)
        self.assertEqual(self.write('post', self.items, {'code': 'new', 'name': '新'}).status_code, 204)

    def test_wrong_parent_and_unknown_id_same_denial(self):
        other = Dictionary.objects.create(code='other', name='其他')
        for path in (f'{self.url}{other.pk}/items/{self.item.pk}/', self.items + '999999/'):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.write('patch', path, {'name': '不应改变'}).status_code, 403)

    def test_write_audit_failure_rolls_back(self):
        with patch('apps.infra.services.dictionaries.record_change', side_effect=DatabaseError):
            self.assertEqual(self.write('patch', self.detail, {'name': '不应保存'}).status_code, 503)
        self.dictionary.refresh_from_db()
        self.assertEqual(self.dictionary.name, '渠道')
        self.assertTrue(AuditLog.objects.filter(action='policy.denied').exists())

    def test_query_audit_is_one_event_and_never_exposes_detail(self):
        before = AuditLog.objects.filter(action='policy.read', resource_code='infra.audit').count()
        response = self.client.get('/api/infra/audit/?action=fixture.event&page_size=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(set(response.json()['results'][0]), {'id', 'created_at', 'action', 'resource_code', 'target_id', 'actor_label'})
        self.assertNotIn('never-return-this', response.content.decode())
        self.assertEqual(AuditLog.objects.filter(action='policy.read', resource_code='infra.audit').count(), before + 1)

    def test_hidden_fields_and_filter_inference_denied(self):
        self.configure(audit_fields=False)
        data = self.client.get(f'/api/infra/audit/{self.event.pk}/').json()
        self.assertEqual(set(data), {'id', 'created_at'})
        self.assertEqual(self.client.get('/api/infra/audit/?action=fixture.event').status_code, 403)
        self.assertEqual(self.client.get('/api/infra/audit/?resource_code=fixture.record').status_code, 403)

    def test_masked_actor_is_server_redacted(self):
        self.configure(masked=True)
        data = self.client.get(f'/api/infra/audit/{self.event.pk}/').json()
        self.assertEqual(data['actor_label'], '***')
        self.assertNotIn('敏感人员', str(data))

    def test_audit_read_failure_does_not_return_prepared_data(self):
        with patch('apps.infra.services.audit_query.record_read', side_effect=DatabaseError):
            response = self.client.get('/api/infra/audit/?action=fixture.event')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('敏感人员', response.content.decode())

    def test_audit_invalid_queries_rejected(self):
        for query in ('action=a&action=b', 'search=secret', 'ordering=actor_label', 'start=bad', 'start=2030-01-01T00:00:00Z&end=2020-01-01T00:00:00Z', 'page_size=101'):
            self.assertEqual(self.client.get('/api/infra/audit/?' + query).status_code, 400)
        self.assertEqual(self.client.get(self.url + '?search=渠道').status_code, 400)

    def test_time_filter_and_missing_detail(self):
        self.assertEqual(self.client.get('/api/infra/audit/?start=2099-01-01T00:00:00Z').json()['count'], 0)
        self.assertEqual(self.client.get('/api/infra/audit/999999/').status_code, 403)

    def test_no_delete_export_download_or_audit_mutations(self):
        self.assertEqual(self.write('delete', self.detail, {}).status_code, 405)
        for method in ('post', 'patch', 'delete'):
            self.assertEqual(self.write(method, f'/api/infra/audit/{self.event.pk}/', {}).status_code, 405)
        for path in ('/api/infra/audit/export/', '/api/infra/dictionaries/download/'):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_role_and_module_revocation_apply_to_existing_session(self):
        Role.objects.filter(pk=self.manager.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        Role.objects.filter(pk=self.manager.pk).update(is_active=True)
        set_module_enabled('infra', False, actor=self.root, catalog=self.catalog)
        self.assertEqual(self.client.get('/api/infra/audit/').status_code, 403)
        self.assertEqual(self.write('patch', self.detail, {'name': '越权'}).status_code, 403)
        self.assertEqual(self.client.get('/api/infra/health/').status_code, 200)

    def test_missing_field_write_is_atomic(self):
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, menus=(), grants=(
            GrantRule('infra.dictionary.action.update', 'ALL', fields=(FieldRule('infra.dictionary.field.name', can_write=True),)),))
        self.assertEqual(self.write('patch', self.detail, {'name': '不提交', 'is_active': False}).status_code, 403)
        self.dictionary.refresh_from_db()
        self.assertEqual(self.dictionary.name, '渠道')
        self.assertTrue(self.dictionary.is_active)

    def test_anonymous_and_csrf_rejected(self):
        self.assertEqual(Client().get(self.url).status_code, 401)
        self.assertEqual(self.client.post(self.url, {'code': 'bad', 'name': '错误'}).status_code, 403)

    def test_dictionary_view_fields_do_not_borrow_update_fields(self):
        replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, menus=(), grants=(
            GrantRule('infra.dictionary.action.view', 'ALL'),
            GrantRule('infra.dictionary.action.update', 'ALL', fields=(FieldRule('infra.dictionary.field.name', 'PLAIN', can_write=True),)),))
        data = self.client.get(self.detail).json()
        self.assertEqual(data, {'id': self.dictionary.pk, 'editable_fields': ['name']})

    def test_revoked_grants_deny_existing_session(self):
        self.configure(view=False, write=False, audit=False)
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        self.assertEqual(self.client.get(f'/api/infra/audit/{self.event.pk}/').status_code, 403)

    def test_same_item_code_allowed_only_in_distinct_dictionary(self):
        other = Dictionary.objects.create(code='other', name='其他')
        self.assertEqual(self.write('post', f'{self.url}{other.pk}/items/', {'code': 'online', 'name': '独立含义'}).status_code, 204)
        self.assertEqual(DictionaryItem.objects.filter(code='online').count(), 2)

    def test_unsupported_department_scope_rejected(self):
        # 全局资源不可伪装部门范围；授权服务在发布配置时就拒绝。
        from django.core.exceptions import PermissionDenied, ValidationError
        with self.assertRaises((PermissionDenied, ValidationError)):
            replace_authorizations(actor=self.root, catalog=self.catalog, role_id=self.manager.pk, menus=(),
                                   grants=(GrantRule('infra.audit.action.view', 'DEPT'),))
