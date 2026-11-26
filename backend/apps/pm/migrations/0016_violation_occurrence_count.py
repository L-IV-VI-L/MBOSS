from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0015_project_department_transfer")]

    operations = [
        migrations.AddField(
            model_name="violation",
            name="occurrence_count",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="violation",
            constraint=models.CheckConstraint(
                condition=models.Q(occurrence_count__isnull=True) | models.Q(occurrence_count__gte=1),
                name="pm_violation_count_positive",
            ),
        ),
    ]
