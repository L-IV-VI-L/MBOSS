import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0022_commission_run_shares")]
    operations = [
        migrations.CreateModel(
            name="PerformanceInputParticipant",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("performance_input", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                        related_name="hour_segments", to="hr.performanceinput")),
                ("participant", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                  related_name="+", to="pm.liveparticipant")),
            ],
            options={"db_table": "hr_performance_input_participant", "constraints": [
                models.UniqueConstraint(fields=("performance_input", "participant"), name="hr_perf_input_part_unique"),
            ]},
        ),
    ]
