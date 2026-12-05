from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("fin", "0013_room_rent_allocation")]
    operations = [
        migrations.AddField(
            model_name="manualexpense", name="reimbursement_payment",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="manual_versions", to="fin.reimbursementpaymentline"),
        ),
    ]
