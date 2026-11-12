import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("hr", "0010_performance_settlement_source"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RosterImportSource",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("source_record_key", models.CharField(max_length=128)),
                ("source_line_key", models.CharField(max_length=64)),
                ("payload_sha256", models.CharField(editable=False, max_length=64)),
                ("first_row_number", models.PositiveIntegerField()),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("employment", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="roster_import_source", to="hr.employment")),
            ],
            options={
                "db_table": "hr_roster_import_source",
                "constraints": [
                    models.UniqueConstraint(fields=("source_record_key", "source_line_key"), name="hr_roster_import_origin_uniq"),
                    models.CheckConstraint(
                        condition=models.Q(first_row_number__gte=2) & ~models.Q(source_record_key="") & ~models.Q(source_line_key="") & ~models.Q(payload_sha256=""),
                        name="hr_roster_import_source_valid",
                    ),
                ],
            },
        ),
    ]
