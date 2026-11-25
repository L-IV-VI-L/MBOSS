"""保留确认时岗级；历史任职在确认后有过更新时，原岗级无法证明。"""
from django.db import migrations, models


def backfill_known_grades(apps, schema_editor):
    alias = schema_editor.connection.alias
    jobs = apps.get_model("hr", "Assignment").objects.using(alias).filter(
        pk=models.OuterRef("assignment_id"), updated_at__lte=models.OuterRef("gross_confirmed_at"),
    ).values("position_grade_level")[:1]
    results = apps.get_model("hr", "PayrollRecord").objects.using(alias)
    results.filter(gross_confirmed_at__isnull=False, position_grade_level_snapshot__isnull=True).update(
        position_grade_level_snapshot=models.Subquery(jobs),
    )


class Migration(migrations.Migration):
    dependencies = [("hr", "0014_commission_scheme_choices")]
    operations = [
        migrations.AddField(model_name="payrollrecord", name="position_grade_level_snapshot",
                            field=models.IntegerField(blank=True, null=True)),
        migrations.RunPython(backfill_known_grades, migrations.RunPython.noop),
    ]
