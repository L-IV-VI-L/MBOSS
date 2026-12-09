"""把已知旧手册的引用转换为当时的章节指纹，未知版本仍由回读检查处理。"""
from django.db import migrations, models


OLD_MANUAL = "f9fef90e9a65e2e4"
REVISIONS = {
    "quick-start": "625b67b68b4aea2d",
    "own-payroll": "9e5b1d2bc758e476",
    "gsv-entry": "ed7cda67176a0da3",
    "cash-receipt": "d0d585b99f500e1a",
    "attendance-upload": "881d46c7ad2d279c",
    "employee-pay-and-expenses": "e84dd714c3ed307c",
    "personal-gsv": "77c33dbb1346c109",
    "live-operations": "b3e38c2df282c555",
    "project-close-and-receipts": "af3d57207dc57765",
    "employee-attendance": "9dfabc58b82b305d",
    "payroll-and-labor": "0b29dd2572062b5b",
    "finance-settlement-and-collections": "c85800f698dac5b1",
    "finance-expenses-and-reports": "f0c6e48fc60d1bbc",
    "operations-review": "7c824e89c799ba7f",
    "roles-and-accounts": "9a8f780633859980",
    "troubleshooting": "133bc74b1f0e51f2",
    "help-troubleshooting": "2513f932de36ab1f",
    "invoice-application-delivery": "fa24a78ecb8da501",
    "bank-receipt-claim": "05ea2fe7e0142a11",
    "receivable-overdue": "3a99d4e6a9b5ceef",
    "collection-followup": "6585982019b57f93",
    "payment-queue": "b373a4b5672b145f",
    "cash-day-reconcile": "8f439283303b506d",
}


def upgrade_citations(apps, schema_editor):
    turns = apps.get_model("assistant", "Turn").objects.using(schema_editor.connection.alias)
    for turn in turns.exclude(citations=[]).only("id", "citations").iterator(chunk_size=200):
        changed = False
        for ref in turn.citations:
            if ref.get("revision") == OLD_MANUAL and ref.get("id") in REVISIONS:
                ref["revision"] = REVISIONS[ref["id"]]
                changed = True
        if changed:
            turns.filter(pk=turn.pk).update(citations=turn.citations)


class Migration(migrations.Migration):
    dependencies = [("assistant", "0001_initial")]
    operations = [
        migrations.AddField(model_name="turn", name="task_context", field=models.JSONField(default=dict)),
        migrations.RunPython(upgrade_citations, migrations.RunPython.noop),
    ]
