"""扩充原单二级科目选项，既有报销行、审批快照及付款凭据保留原编码。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("fin", "0008_invoice_settlement_basis")]

    operations = [
        migrations.AlterField(
            model_name="reimbursementline", name="subcategory_code",
            field=models.CharField(max_length=32, choices=[
                ("EQUIPMENT", "设备采购"), ("TRAVEL", "差旅费用"), ("OFFICE", "办公费用"),
                ("ENTERTAINMENT", "招待费用"), ("RENT_UTILITIES", "房租及水电"),
                ("BENEFITS", "福利及补贴"), ("ALLOCATION_DEPRECIATION", "分摊及设备折旧"),
                ("LIVE_SUPPLIES", "直播耗材采购"), ("RENT_UTILITIES_RENOVATION", "房租水电及装修"),
                ("LIVE_PROPS_PURCHASE", "直播及道具采购"), ("HANDLING_FEE", "手续费"),
                ("FINANCIAL_INTEREST", "财务利息"), ("OTHER", "其他费用"),
            ]),
        ),
    ]
