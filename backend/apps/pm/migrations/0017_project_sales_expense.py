"""新增经理手工填报表；已有账单和月结金额不回填为经理申报。"""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0016_violation_occurrence_count"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="ProjectSalesExpense",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("period_month", models.DateField()),
                ("revision_no", models.PositiveIntegerField()),
                ("sales_expense", models.DecimalField(decimal_places=2, max_digits=18)),
                ("source_reference", models.CharField(max_length=255)),
                ("request_key", models.CharField(max_length=64, unique=True)),
                ("project", models.ForeignKey(on_delete=models.PROTECT, related_name="sales_reports", to="pm.project")),
                ("project_version", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to="pm.projectversion")),
                ("submitted_by", models.ForeignKey(on_delete=models.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "pm_project_sales_expense",
                "constraints": [
                    models.UniqueConstraint(fields=["project", "period_month", "revision_no"], name="pm_sales_month_revision"),
                    models.CheckConstraint(condition=models.Q(period_month__day=1, revision_no__gt=0, sales_expense__gte=0),
                                           name="pm_sales_valid_report"),
                ],
            },
        ),
    ]
