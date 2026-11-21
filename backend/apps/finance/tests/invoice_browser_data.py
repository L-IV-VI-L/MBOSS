"""为正式 Edge 工作台准备一份已超过登记更正期限的虚构原票。"""
from datetime import timedelta
from unittest.mock import patch

from django.db import transaction
from django.utils import timezone

from apps.finance.services import invoices


@transaction.atomic
def seed_expired_invoice(project, actor):
    confirmed = timezone.now() - timedelta(days=35)
    day = timezone.localdate(confirmed, invoices.BEIJING)
    month = day.replace(day=1)
    for number in ("EDGE-ORIGINAL-30", "EDGE-VOIDABLE-30"):
        row = invoices.draft(project, dict(project_id=project.pk, issued_on=day, business_period_month=month,
                                          settlement_period_month=month, subject_code="EDGE", issuer_name="演练销方",
                                          invoice_type="电子普票", invoice_no=number, gross_amount="106.00",
                                          source_record_key=number), actor, "create-" + number)
        with patch("apps.finance.services.invoices.now", return_value=confirmed):
            invoices.apply_command(row, "confirm", {}, actor, "confirm-" + number, row.action_version)
