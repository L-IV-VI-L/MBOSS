"""旧员工保持未绑定，本人范围只匹配明确指定的账号。"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0011_roster_import_source"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name="employee", name="account",
                            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                       related_name="+", to=settings.AUTH_USER_MODEL)),
    ]
