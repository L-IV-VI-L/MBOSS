"""无需数据库的模块声明完整校验与安全命令默认行为测试。"""

from dataclasses import replace
from io import StringIO
from types import SimpleNamespace

from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from apps.rbac.services.declarations import (
    ActionSpec, CatalogError, FieldClass, FieldSpec, MenuSpec, ModuleSpec, Ownership,
    build_catalog,
)
from apps.rbac.services.registry import get_catalog
from apps.rbac.tests.catalog_fixtures import ADAPTER, DEMO, RECORD


class CatalogDeclarationTests(SimpleTestCase):
    """未知声明不得形成部分目录；只读检查在开发库为空时也应可运行。"""

    def build(self, resource=RECORD):
        """以只替换单一资源的方式测试声明边界。"""
        return build_catalog((replace(DEMO, resources=(resource,)),))

    def test_complete_catalog_is_immutable_and_preserves_adapter(self):
        catalog = self.build()
        self.assertIs(catalog.resources["demo.record"].adapter, ADAPTER)
        with self.assertRaises(TypeError):
            catalog.modules["extra"] = DEMO

    def test_unknown_contract_version_is_rejected(self):
        with self.assertRaises(CatalogError):
            build_catalog((replace(DEMO, contract_version=2),))

    def test_duplicate_and_reserved_module_codes_are_rejected(self):
        for declarations in ((DEMO, DEMO), (replace(DEMO, code="platform"),)):
            with self.subTest(declarations=declarations), self.assertRaises(CatalogError):
                build_catalog(declarations)

    def test_non_contract_identifier_is_rejected_before_database_access(self):
        for code in ("Demo", "demo-test", "1demo", "demo\n"):
            with self.subTest(code=code), self.assertRaises(CatalogError):
                build_catalog((replace(DEMO, code=code),))

    def test_mutable_or_unknown_declarations_are_rejected(self):
        with self.assertRaises(CatalogError):
            build_catalog([DEMO])
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, actions=(object(),)))

    def test_duplicate_keys_in_one_kind_are_rejected(self):
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, actions=(ActionSpec("view", "一"), ActionSpec("view", "二"))))

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, scopes=frozenset({"PROJECT"})))

    def test_department_scope_requires_query_adapter(self):
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, adapter=replace(ADAPTER, department_filter=None)))

    def test_self_scope_requires_owner_query_adapter(self):
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, adapter=replace(ADAPTER, owner_filter=None)))

    def test_missing_object_or_target_adapter_is_rejected(self):
        for key in ("object_context", "target_context"):
            with self.subTest(key=key), self.assertRaises(CatalogError):
                self.build(replace(RECORD, adapter=replace(ADAPTER, **{key: None})))

    def test_fields_must_be_explicitly_classified(self):
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, fields=(FieldSpec("unknown", "未分类", None),)))

    def test_sensitive_public_and_writable_internal_fields_are_rejected(self):
        fields = (
            FieldSpec("salary", "敏感数据", FieldClass.PUBLIC, is_sensitive=True),
            FieldSpec("secret", "内部字段", FieldClass.INTERNAL, writable=True),
        )
        for field in fields:
            with self.subTest(field=field.key), self.assertRaises(CatalogError):
                self.build(replace(RECORD, fields=(field,)))

    def test_masker_is_optional_but_must_be_trusted_callable(self):
        self.build(replace(RECORD, fields=(FieldSpec("amount", "金额", FieldClass.CONTROLLED),)))
        with self.assertRaises(CatalogError):
            self.build(replace(RECORD, fields=(FieldSpec("amount", "金额", FieldClass.CONTROLLED, masker="eval"),)))

    def test_read_actions_cannot_request_field_writes(self):
        for key in ("view", "export", "download"):
            with self.subTest(key=key), self.assertRaises(CatalogError):
                self.build(replace(RECORD, actions=(ActionSpec(key, "读取", allows_write=True),)))

    def test_list_detail_use_view_and_custom_action_requires_state_rule(self):
        for key in ("list", "detail", "approve"):
            with self.subTest(key=key), self.assertRaises(CatalogError):
                self.build(replace(RECORD, actions=(ActionSpec(key, "动作"),)))
        self.build(replace(RECORD, actions=(ActionSpec("approve", "审批", state_rule="仅待审记录"),)))

    def test_menu_cycle_unknown_parent_and_external_path_are_rejected(self):
        menus = (
            MenuSpec("list", "列表", parent="demo.record.menu.list"),
            MenuSpec("list", "列表", parent="demo.record.menu.missing"),
            MenuSpec("list", "列表", path="//example.invalid"),
        )
        for menu in menus:
            with self.subTest(menu=menu), self.assertRaises(CatalogError):
                self.build(replace(RECORD, menus=(menu,)))

    def test_menu_parent_cannot_cross_modules(self):
        other = ModuleSpec("other", "另一模块", (replace(RECORD, menus=(MenuSpec("list", "列表", parent="demo.record.menu.list"),)),))
        with self.assertRaises(CatalogError):
            build_catalog((DEMO, other))

    def test_object_and_target_context_use_explicit_account_mapping(self):
        record = SimpleNamespace(department_id=2, owner_user_id=11)
        self.assertEqual(ADAPTER.object_context(record), Ownership(2, 11))
        self.assertEqual(ADAPTER.target_context({"department_id": 3}), Ownership(3, None))

    @override_settings(MBOSS_MODULE_DECLARATIONS=("apps.rbac.tests.catalog_fixtures.DEMO",))
    def test_configured_loader_and_default_command_never_query_database(self):
        self.assertIn("demo.record", get_catalog().resources)
        output = StringIO()
        call_command("sync_modules", stdout=output)
        self.assertIn("未访问数据库", output.getvalue())

    @override_settings(MBOSS_MODULE_DECLARATIONS=("apps.rbac.tests.missing.DECLARATION",))
    def test_missing_configured_declaration_is_rejected(self):
        with self.assertRaises(CatalogError):
            get_catalog()
