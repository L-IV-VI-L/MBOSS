"""通过隔离库核对人力资源迁移及正式路由边界。"""

from django.apps import apps
from django.db import connection, models
from django.test import SimpleTestCase, TestCase


REQUIRED_TABLES = {
    "hr_employee_month_cost", "hr_employee_month_cost_line",
    "hr_payroll_adjustment", "hr_payroll_batch", "hr_payroll_line", "hr_payroll_record", "hr_tax_input", "hr_payment_feedback",
    "hr_performance_item", "hr_performance_item_component", "hr_performance_item_source",
    "hr_wage_standard", "hr_wage_standard_item", "hr_social_input", "hr_social_input_item",
    "hr_attendance_month",
    "hr_attendance_evidence",
    "hr_performance_input",
    "hr_performance_input_source",
    "hr_special_event",
    "hr_employee",
    "hr_employee_private",
    "hr_employment",
    "hr_assignment",
    "hr_position",
    "hr_performance_plan",
    "hr_performance_plan_version",
    "hr_performance_plan_component",
    "hr_performance_plan_rule",
    "hr_member_plan",
}

REQUIRED_UNIQUENESS = {
    "hr_employment": {("employee_no",), ("employee_id", "episode_no")},
    "hr_position": {("department_id", "code")},
    "hr_wage_standard": {("corrects_draft_id",), ("employee_id", "version_no")},
    "hr_performance_plan_version": {("plan_id", "version_no")},
    "hr_member_plan": {
        ("project_room_id", "role_code", "valid_from", "revision_no"),
        ("project_id", "role_code", "valid_from", "revision_no"),
        ("manager_employee_id", "role_code", "valid_from", "revision_no"),
    },
}


class HrMigrationSchemaTests(TestCase):
    """核对任用、版本和方案适用范围的数据库级约束。"""

    def test_migrated_hr_tables(self):
        hr_models = apps.get_app_config("hr").get_models()
        model_by_table = {model._meta.db_table: model for model in hr_models}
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

    def test_member_plan_stores_scope_and_confirmed_version_constraints(self):
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(cursor, "hr_member_plan")

        self.assertTrue(constraints["hr_member_plan_scope_anchor"]["check"])
        self.assertTrue(constraints["hr_member_plan_trial_evidence"]["check"])
        foreign_keys = {
            (tuple(item["columns"]), item["foreign_key"])
            for item in constraints.values()
            if item["foreign_key"]
        }
        self.assertIn((("plan_version_id",), ("hr_performance_plan_version", "id")), foreign_keys)
        self.assertIn((("project_room_id",), ("pm_project_room", "id")), foreign_keys)


class HrRouteBoundaryTests(SimpleTestCase):
    """确认正式业务列表通过统一授权接口公开。"""

    def test_resource_bound_to_formal_route(self):
        from django.urls import resolve
        from apps.rbac.api.base import ResourceAPIView

        view = resolve("/api/hr/employees/").func.view_class
        self.assertTrue(issubclass(view, ResourceAPIView))
        self.assertEqual(view.resource_code, "hr.employee")
