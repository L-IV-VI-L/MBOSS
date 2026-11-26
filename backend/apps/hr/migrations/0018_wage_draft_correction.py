"""把草稿更正来源与已确认工资的生效前版分别留存。"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("hr", "0017_withdrawn_employee")]
    operations = [
        migrations.AddField(model_name="wagestandard", name="corrects_draft",
                            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                       related_name="draft_successor", to="hr.wagestandard")),
    ]
