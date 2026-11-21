"""通过隔离库核对项目管理迁移及正式路由边界。"""

from django.apps import apps
from django.db import connection, models
from django.test import SimpleTestCase, TestCase


REQUIRED_TABLES = {
    "pm_target_breakdown",
    "pm_labor_allocation", "pm_labor_allocation_batch", "pm_labor_allocation_source", "pm_month_result", "pm_month_result_source",
    "pm_shift_template", "pm_shift", "pm_shift_participant", "pm_shift_change",
    "pm_schedule_release", "pm_schedule_release_item", "pm_schedule_notification",
    "pm_metric_definition", "pm_metric_capture", "pm_metric_capture_value", "pm_session_metric", "pm_performance_attribution",
    "pm_violation", "pm_violation_party",
    "pm_settlement_feedback", "pm_monthly_finance_input", "pm_expense_input",
    "pm_client",
    "pm_code_sequence",
    "pm_live_room",
    "pm_project",
    "pm_project_member",
    "pm_project_room",
    "pm_project_terms",
    "pm_project_version",
    "pm_live_session",
    "pm_live_participant",
    "pm_monthly_metric",
    "pm_business_day_review",
    "pm_monthly_target",
}

REQUIRED_UNIQUENESS = {
    "pm_client": {("create_request_key",), ("code_month", "sequence_no")},
    "pm_project": {("create_request_key",), ("code_month", "sequence_no")},
    "pm_project_room": {("project_id", "room_id", "valid_from")},
    "pm_monthly_target": {("project_id", "period_month", "revision_no")},
    "pm_monthly_metric": {("project_id", "period_month", "revision_no")},
    "pm_business_day_review": {("project_id", "business_date", "revision_no"), ("project_id", "request_key"), ("supersedes_id",)},
}


class ProjectMigrationSchemaTests(TestCase):
    """在真实迁移库检查表结构，覆盖项目建档及经营版本的唯一性。"""

    def test_migrated_project_tables(self):
        project_models = apps.get_app_config("pm").get_models()
        model_by_table = {model._meta.db_table: model for model in project_models}
        self.assertLessEqual(REQUIRED_TABLES, model_by_table.keys())

        with connection.cursor() as cursor:
            introspection = connection.introspection
            self.assertLessEqual(REQUIRED_TABLES, set(introspection.table_names(cursor)))
            for table, model in model_by_table.items():
                with self.subTest(table=table):
                    fields = model._meta.local_fields
                    columns = {column.name: column for column in introspection.get_table_description(cursor, table)}
                    constraints = introspection.get_constraints(cursor, table)
                    foreign_keys = {
                        (tuple(item["columns"]), item["foreign_key"])
                        for item in constraints.values()
                        if item["foreign_key"]
                    }
                    unique_keys = {tuple(item["columns"]) for item in constraints.values() if item["unique"]}
                    self.assertEqual(set(columns), {field.column for field in fields})
                    self.assertLessEqual(REQUIRED_UNIQUENESS.get(table, set()), unique_keys)
                    for field in fields:
                        self.assertEqual(columns[field.column].null_ok, field.null, field.column)
                        if isinstance(field, models.ForeignKey) and field.db_constraint:
                            target = field.target_field
                            self.assertIn(((field.column,), (target.model._meta.db_table, target.column)), foreign_keys)
                    for constraint in model._meta.constraints:
                        if isinstance(constraint, models.CheckConstraint):
                            self.assertTrue(constraints[constraint.name]["check"], constraint.name)
                        elif isinstance(constraint, models.UniqueConstraint):
                            self.assertTrue(constraints[constraint.name]["unique"], constraint.name)


class ProjectRouteBoundaryTests(SimpleTestCase):
    """确认正式业务列表通过统一授权接口公开。"""

    def test_resource_bound_to_formal_route(self):
        from django.urls import resolve
        from apps.rbac.api.base import ResourceAPIView

        view = resolve("/api/pm/projects/").func.view_class
        self.assertTrue(issubclass(view, ResourceAPIView))
        self.assertEqual(view.resource_code, "pm.project")
