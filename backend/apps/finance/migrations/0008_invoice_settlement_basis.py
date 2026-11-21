"""保留首次开票的结算版本、全额参考及调额理由，既有发票继续沿原登记来源查阅。"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("fin", "0007_invoice_replacement")]

    operations = [
        migrations.AddField(
            model_name="invoice", name="settlement_feedback",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="+", to="pm.settlementfeedback"),
        ),
        migrations.AddField(
            model_name="invoice", name="suggested_gross_amount",
            field=models.DecimalField(blank=True, null=True, decimal_places=2, max_digits=18),
        ),
        migrations.AddField(
            model_name="invoice", name="initial_adjustment_reason",
            field=models.CharField(blank=True, max_length=255),
        ),
    ]
