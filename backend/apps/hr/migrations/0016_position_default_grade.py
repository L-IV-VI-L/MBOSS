"""岗位默认岗级供新任职采用，已有岗位和历次任职保留原值。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0015_payroll_grade_snapshot")]
    operations = [
        migrations.AddField(model_name="position", name="default_grade_level",
                            field=models.IntegerField(blank=True, null=True)),
    ]
