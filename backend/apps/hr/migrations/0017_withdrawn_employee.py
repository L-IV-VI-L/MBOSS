"""追加误建撤销状态；旧员工与已归档档案继续沿用原状态。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0016_position_default_grade")]
    operations = [
        migrations.AlterField(model_name="employee", name="record_state_code", field=models.CharField(
            choices=[("ACTIVE", "可用"), ("ARCHIVED", "已归档"), ("WITHDRAWN", "误建已撤销")],
            default="ACTIVE", max_length=32,
        )),
    ]
