"""结算参考的全额、历史版本与首版理由随单留存。"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from apps.core.models import User
from apps.finance.invoice_models import Invoice
from apps.finance.services import invoices
from apps.finance.services.income import record_income
from apps.finance.tests.test_receivables import ReceivableFixtures
from apps.pm.services.finance_inputs import confirm_settlement_feedback


class SettlementInvoiceVersionsTests(ReceivableFixtures, TestCase):
    def setUp(self):
        self.project = self.create_projects()[0]
        self.actor = User.objects.create_user("fin04_operator")

    def settlement(self, amount, prior=None):
        values = dict(settlement_amount=amount, recognized_income_amount="800.00", source_reference="已核对结算",
                      business_period_month="2026-10-01", settlement_period_month="2026-11-01",
                      settled_at="2026-11-02T10:00:00+08:00", correction_reason="双方更正结算金额" if prior else None)
        row = record_income(self.project.pk, "OCT-SET", values, actor_id=self.actor.pk, prior=prior)
        return confirm_settlement_feedback(row.pk, actor_id=self.actor.pk)

    def invoice(self, settlement, number, gross, reason=""):
        values = dict(project_id=self.project.pk, settlement_feedback_id=settlement.pk, source_record_key=number,
                      invoice_no=number, gross_amount=gross, initial_adjustment_reason=reason,
                      business_period_month="2026-10-01", settlement_period_month="2026-11-01", issued_on="2026-11-03",
                      subject_code="SELLER", issuer_name="测试公司", invoice_type="电子普票")
        return invoices.draft(self.project, values, self.actor, "draft-" + number)

    def test_source_revised_after_draft_requires_reselection_but_retries_and_void_still_work(self):
        original = self.settlement("0")
        pending = self.invoice(original, "ZERO", "0")
        self.assertEqual(pending.suggested_gross_amount, Decimal("0.00"))
        revision = self.settlement("30.00", original)
        replay = self.invoice(original, "ZERO", "0")
        self.assertEqual(replay.pk, pending.pk)
        with self.assertRaisesMessage(ValidationError, "结算依据已变化"):
            invoices.apply_command(pending, "confirm", {}, self.actor, "old-sign", 1)
        pending.refresh_from_db()
        self.assertEqual((pending.status_code, pending.feedback_id), ("DRAFT", None))
        invoices.apply_command(pending, "void", {}, self.actor, "void", 1)
        current = self.invoice(revision, "CURRENT", "30")
        invoices.apply_command(current, "confirm", {}, self.actor, "new-sign", 1)
        invoices.apply_command(current, "confirm", {}, self.actor, "new-sign", 1)
        self.assertEqual(current.suggested_gross_amount, Decimal("30.00"))

    def test_split_documents_keep_full_reference_and_their_first_reason_through_corrections(self):
        original = self.settlement("100.00")
        first = self.invoice(original, "SPLIT-1", "40", "第一期")
        second = self.invoice(original, "SPLIT-2", "60", "第二期")
        for doc in (first, second):
            self.assertEqual(doc.suggested_gross_amount, Decimal("100.00"))
            invoices.apply_command(doc, "confirm", {}, self.actor, "sign-" + doc.invoice_no, 1)
        self.settlement("115.00", original)
        invoices.apply_command(first, "revise", {"gross_amount": "41", "correction_reason":"更正首张票面"},
                               self.actor, "amend", first.action_version)
        changed = Invoice.objects.get(supersedes=first)
        invoices.apply_command(changed, "confirm", {}, self.actor, "amend-sign", 1)
        self.assertEqual((changed.settlement_feedback_id, changed.suggested_gross_amount, changed.initial_adjustment_reason),
                         (original.pk, Decimal("100.00"), "第一期"))
        self.assertEqual(changed.correction_reason, "更正首张票面")
        # 另办红票独立保存其凭据，首次开票依据沿关联原票查回。
        with patch("apps.finance.services.invoices.now", return_value=first.confirmed_at + timedelta(days=31)):
            invoices.apply_command(changed, "credit", {
                "business_period_month": "2026-10-01", "settlement_period_month": "2026-12-01",
                "issued_on": "2026-12-10", "invoice_no": "REFUND", "gross_amount": "1", "exception_voucher":"红票凭据",
            }, self.actor, "credit", changed.action_version)
        credit = Invoice.objects.get(exception_origin=changed)
        self.assertEqual((credit.settlement_feedback_id, credit.suggested_gross_amount, credit.initial_adjustment_reason),
                         (None, None, ""))
        self.assertEqual(credit.exception_origin.initial_adjustment_reason, "第一期")
