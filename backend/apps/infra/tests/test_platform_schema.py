"""在真实迁移后的隔离库中核对平台模型对应的列和外键。"""

from django.apps import apps
from django.db import connection
from django.test import TestCase


class PlatformMigrationSchemaTests(TestCase):
    """补足静态迁移检查，避免把 ORM 定义误当作已生成的数据库结构。"""

    def test_platform_columns_and_foreign_keys_match_migrated_schema(self):
        """核对 14 个自有表和新增框架会话表，防止认证存储漏迁移。"""
        models = [
            model
            for label in ("core", "org", "rbac", "infra")
            for model in apps.get_app_config(label).get_models()
        ]
        # 增加平台实体时需重新评审本清单，不把框架附属表误计为自有实体。
        self.assertEqual(len(models), 14)
        with connection.cursor() as cursor:
            tables = set(connection.introspection.table_names(cursor))
            self.assertIn("core_user", tables)
            self.assertIn("django_session", tables)
            self.assertNotIn("auth_user", tables)
            for model in models:
                table = model._meta.db_table
                with self.subTest(table=table):
                    self.assertIn(table, tables)
                    columns = {
                        column.name: column
                        for column in connection.introspection.get_table_description(cursor, table)
                    }
                    fields = model._meta.local_fields
                    self.assertEqual(set(columns), {field.column for field in fields})
                    constraints = connection.introspection.get_constraints(cursor, table)
                    foreign_keys = {
                        (tuple(value["columns"]), value["foreign_key"])
                        for value in constraints.values()
                        if value["foreign_key"]
                    }
                    for field in fields:
                        with self.subTest(field=field.name):
                            self.assertEqual(columns[field.column].null_ok, field.null)
                            if field.many_to_one:
                                target = field.remote_field.model._meta.db_table
                                self.assertIn(
                                    ((field.column,), (target, field.target_field.column)),
                                    foreign_keys,
                                )
