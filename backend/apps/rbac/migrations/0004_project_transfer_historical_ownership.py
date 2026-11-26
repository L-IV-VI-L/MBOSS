"""迁移三个已发布资源的归属定义；现有角色、范围、动作和字段授权保持原记录。"""

from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError


KEYS = (
    ("finance.income", "pm_settlement_feedback.project.department_id.v1", "confirmed_department_id"),
    ("pm.schedule_release", "pm_schedule_release.project.department_id.v1", "published_department_id"),
    ("pm.shift", "pm_shift.project_room.project.department_id.v1", "project_version__department_id"),
)


def change_keys(apps, schema_editor, reverse=False):
    resources = apps.get_model("rbac", "Resource").objects.using(schema_editor.connection.alias)
    for code, original, suffix in KEYS:
        old, new = original, original + "." + suffix
        if reverse:
            old, new = new, old
        row = resources.select_for_update().filter(code=code).first()
        if not row or not row.definition:
            continue
        definition = dict(row.definition)
        if definition.get("ownership_key") == new:
            continue
        if definition.get("ownership_key") != old:
            raise RuntimeError(f"{code} 的现有归属版本与迁移基线不符。")
        definition["ownership_key"] = new
        resources.filter(pk=row.pk).update(definition=definition)


def apply_keys(apps, schema_editor):
    change_keys(apps, schema_editor)


def restore_keys(apps, schema_editor):
    transfers = apps.get_model("pm", "ProjectDepartmentTransfer").objects.using(schema_editor.connection.alias)
    if transfers.filter(status_code__in=("APPROVED", "APPLIED")).exists():
        raise IrreversibleError("已有批准的转部门记录，回退当前部门鉴权会改变历史数据可见范围。")
    change_keys(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("rbac", "0003_resource_definition"), ("pm", "0015_project_department_transfer")]
    operations = [migrations.RunPython(apply_keys, restore_keys, atomic=True)]
