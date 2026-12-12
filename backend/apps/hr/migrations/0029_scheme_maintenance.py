"""历史方案从第一修订开始。删除草稿和专项模板只标记归档时间。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0028_employee_demographic_revision")]

    operations = [
        migrations.AddField(model_name="commissionscheme", name="revision", field=models.PositiveIntegerField(default=1)),
        migrations.AddField(model_name="projectcommissionrule", name="archived_at", field=models.DateTimeField(null=True)),
        migrations.AddField(model_name="specialrewardtemplate", name="archived_at", field=models.DateTimeField(null=True)),
    ]
