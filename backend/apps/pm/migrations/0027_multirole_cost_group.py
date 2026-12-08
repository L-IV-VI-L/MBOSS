"""新增已有分摊来源的多岗分类，历史单岗记录保持原分类。"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm", "0026_role_month_basis")]
    operations = [
        migrations.AlterField(
            model_name="laborallocationsource",
            name="personnel_group_code",
            field=models.CharField(
                max_length=32,
                choices=[
                    ("HOST", "主播"),
                    ("PM", "PM"),
                    ("CONTROLLER", "场控"),
                    ("CONTENT", "内容"),
                    ("DEPT_MANAGER", "部门经理"),
                    ("MANAGEMENT", "管理层"),
                    ("MULTI", "多岗"),
                    ("UNRESOLVED", "分类待确认"),
                ],
            ),
        )
    ]
