"""分别追踪月报采用的实播场次被确认更正的时间。"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0012_live_fact_versions")]

    operations = [
        migrations.AddField(
            model_name="monthlymetric",
            name="live_fact_invalidated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
