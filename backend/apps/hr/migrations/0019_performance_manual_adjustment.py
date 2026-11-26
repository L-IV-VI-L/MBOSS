"""关联人工增减的原绩效版本和当期工资部门，原有工资奖扣继续使用原来源。"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0018_wage_draft_correction")]

    operations = [
        migrations.AddField(
            model_name="payrolladjustment", name="manual_result",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="manual_adjustments", to="hr.performanceitem"),
        ),
        migrations.AddField(
            model_name="payrolladjustment", name="manual_department",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="+", to="org.department"),
        ),
        migrations.AddConstraint(
            model_name="payrolladjustment", constraint=models.CheckConstraint(
                condition=models.Q(manual_result__isnull=True) | (
                    models.Q(source_system_code="HR_MANUAL_PERFORMANCE", created_by__isnull=False)
                    & (~models.Q(status_code="CONFIRMED") | (
                        models.Q(confirmed_by__isnull=False) & ~models.Q(confirmed_by=models.F("created_by"))))
                ), name="hr_manual_adjustment_review",
            ),
        ),
    ]
