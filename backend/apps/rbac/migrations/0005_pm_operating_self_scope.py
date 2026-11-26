"""更新五类原单的归属版本，仅为 view 开放关系型本人范围。保留现有账号、角色和授权。"""

from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError


PREVIOUS = {
    "shift": "pm_shift.project_room.project.department_id.v1.project_version__department_id",
    "live_session": "pm_live_session.project_room.project.department_id.v1",
    "participant": "pm_live_participant.session.project_room.project.department_id.v1",
    "live_interval": "pm_session_metric.session.project_room.project.department_id.v1",
    "attribution": "pm_performance_attribution.live_participant.session.project_room.project.department_id.v1",
}


def update_definitions(apps, schema_editor, *, reverse=False):
    db = schema_editor.connection.alias
    resources = apps.get_model("rbac", "Resource").objects.using(db)
    for key, old in PREVIOUS.items():
        code = "pm." + key
        row = resources.select_for_update().filter(code=code).first()
        if row is None or not row.definition:
            continue
        definition = dict(row.definition)
        new = code + ".operating_view.v2"
        expected, replacement = (new, old) if reverse else (old, new)
        if definition.get("ownership_key") == replacement:
            continue
        if definition.get("ownership_key") != expected:
            raise RuntimeError("经营数据归属版本与迁移基线不符：" + code)
        scopes = set(definition["scopes"])
        if reverse:
            scopes.discard("SELF")
            definition.pop("self_scope_view_only", None)
        else:
            scopes.add("SELF")
            definition["self_scope_view_only"] = True
        definition.update(ownership_key=replacement, scopes=sorted(scopes))
        resources.filter(pk=row.pk).update(definition=definition)


def apply(apps, schema_editor):
    update_definitions(apps, schema_editor)


def restore(apps, schema_editor):
    db = schema_editor.connection.alias
    grants = apps.get_model("rbac", "Grant").objects.using(db)
    transfers = apps.get_model("pm", "ProjectDepartmentTransfer").objects.using(db)
    if grants.filter(scope="SELF", permission__resource__code__in=["pm." + key for key in PREVIOUS]).exists():
        raise IrreversibleError("已有经营数据本人授权，请先在平台撤回对应授权再回退。")
    if transfers.filter(status_code__in=("APPROVED", "APPLIED")).exists():
        raise IrreversibleError("已有批准的转部门记录，回退可能改变实播历史的可见范围。")
    update_definitions(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("rbac", "0004_project_transfer_historical_ownership")]
    operations = [migrations.RunPython(apply, restore, atomic=True)]
