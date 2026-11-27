"""工资奖扣类别增加原图的其他扣罚，原有工资行和金额保持原版本。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0019_performance_manual_adjustment")]
    operations = [
        migrations.AlterField(
            model_name="payrolladjustment", name="adjustment_category_code",
            field=models.CharField(max_length=32, choices=[
                ("REWARD", "奖励"), ("PENALTY", "扣罚"), ("OTHER_PENALTY", "其他扣罚"),
                ("BUSINESS", "经营调整"), ("CORRECTION", "历史补差"),
            ]),
        ),
    ]
