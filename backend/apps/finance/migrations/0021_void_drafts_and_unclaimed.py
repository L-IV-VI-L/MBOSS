"""保留原件和原编号。先创建有效流水唯一键，最后解除旧键，避免迁移期间失去防重。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("fin", "0020_daily_finance_workflows")]

    operations = [
        migrations.AddField(
            model_name="manualexpense", name="voided_at", field=models.DateTimeField(null=True),
        ),
        migrations.AddConstraint(
            model_name="manualexpense",
            constraint=models.CheckConstraint(
                condition=models.Q(confirmed_at__isnull=True) | models.Q(voided_at__isnull=True),
                name="fin_manual_void_unconfirmed"),
        ),
        migrations.AddField(
            model_name="bankentry", name="active_slot", field=models.BooleanField(null=True, default=True, db_default=True),
        ),
        migrations.AddConstraint(
            model_name="bankentry",
            constraint=models.UniqueConstraint(
                fields=("account_ref", "bank_reference", "active_slot"), name="fin_bank_live_reference"),
        ),
        migrations.AddConstraint(
            model_name="bankentry",
            constraint=models.CheckConstraint(
                condition=models.Q(active_slot=True) | models.Q(active_slot__isnull=True), name="fin_bank_slot_valid"),
        ),
        migrations.RemoveConstraint(model_name="bankentry", name="fin_bank_reference_unique"),
    ]
