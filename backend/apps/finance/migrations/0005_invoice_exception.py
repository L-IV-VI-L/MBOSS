"""保留超期另行办理的票据、原版关联以及外部冲红或重开凭据号。"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("fin", "0004_invoice_ledger")]
    operations = [
        migrations.AddField(model_name="invoice", name="exception_origin",
                            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                    related_name="exception_invoices", to="fin.invoice")),
        migrations.AddField(model_name="invoice", name="exception_kind",
                            field=models.CharField(blank=True, max_length=12, choices=[("CREDIT", "冲红"), ("REISSUE", "重开")])),
        migrations.AddField(model_name="invoice", name="exception_voucher", field=models.CharField(blank=True, max_length=128)),
    ]
