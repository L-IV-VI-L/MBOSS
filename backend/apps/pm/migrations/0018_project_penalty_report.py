"""保存部门经理填报的月度扣罚及其采用基线，原财务输入保留。"""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0017_project_sales_expense"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="ProjectPenaltyReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("period_month", models.DateField()),
                ("revision_no", models.PositiveIntegerField()),
                ("project_penalty", models.DecimalField(decimal_places=2, max_digits=18)),
                ("source_reference", models.CharField(max_length=255)),
                ("baseline", models.CharField(max_length=32)),
                ("request_key", models.CharField(max_length=64, unique=True)),
                ("project", models.ForeignKey(on_delete=models.PROTECT, related_name="penalty_reports", to="pm.project")),
                ("project_version", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to="pm.projectversion")),
                ("submitted_by", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "pm_project_penalty_report",
                "constraints": [
                    models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_penalty_month_revision"),
                    models.CheckConstraint(condition=models.Q(period_month__day=1, revision_no__gt=0, project_penalty__gte=0),
                                           name="pm_penalty_valid_report"),
                ],
            },
        ),
    ]
