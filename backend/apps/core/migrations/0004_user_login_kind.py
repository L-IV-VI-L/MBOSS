"""区分手机号和用户名。既有账号全部沿用原标识，不改密码或认证版本。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0003_login_bucket")]
    operations = [
        migrations.AddField(
            model_name="user",
            name="login_kind",
            field=models.CharField(choices=[("NAMED", "用户名"), ("MOBILE", "员工手机号")],
                                   default="NAMED", max_length=8),
        ),
    ]
