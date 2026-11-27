"""品牌对账先于实播汇总时保留未知时长，既有月报值原样保留。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0018_project_penalty_report")]
    operations = [migrations.AlterField(model_name="monthlymetric", name="live_duration_seconds",
                                        field=models.IntegerField(blank=True, null=True))]
