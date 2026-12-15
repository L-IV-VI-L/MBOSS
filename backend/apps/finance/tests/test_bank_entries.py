"""银行到账防重、认领与核销原子性，以及结清后冲回的账龄回放。"""
from datetime import date, datetime
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature

from apps.core.models import User
from apps.finance.bank_models import BankClaim, BankEntry
from apps.finance.services import bank_entries, receivables
from apps.finance.tests.test_receivables import OCT, NOV, ReceivableFixtures
from apps.pm.models import SettlementFeedback


class BankFlowTests(ReceivableFixtures, TestCase):
    def setUp(self):
        self.a, self.b = self.create_projects()
        self.actor = User.objects.create(username="bank-test")
        self.raw = dict(account_ref="CNY-A",bank_reference="TX-1",payer="合成客户",
                        amount="100000.00",occurred_at="2026-10-30T10:15:00+08:00")
        self.clock = patch("django.utils.timezone.now", return_value=datetime(2026,12,9,tzinfo=ZoneInfo("Asia/Shanghai")))
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.entry, _ = bank_entries.register(self.a.department_id,self.actor.pk,self.raw)

    def part(self, project, amount, ar=None, key=None):
        return bank_entries.claim(self.entry.pk,project,amount,OCT,OCT,key or uuid4(),self.actor.pk,
                                  receivable=ar,effective_on=NOV if ar else None)

    def test_withdrawal_excludes_claims_and_reconciled_entries(self):
        """部分认领和已纳入日终核对的银行原件均不能撤销。"""
        from apps.finance.daily_models import CashDay

        command = {"request_key":"withdraw", "correction_reason":"重复登记"}
        self.part(self.a, "1")
        with self.assertRaises(ValidationError):
            bank_entries.void_unclaimed(self.entry, self.actor, command)
        other, _ = bank_entries.register(self.a.department_id, self.actor.pk, dict(self.raw, bank_reference="TX-2"))
        CashDay.objects.create(department_id=self.a.department_id, account_ref=other.account_ref,
            day=date(2026,10,30), opening=0, incoming=200000, outgoing=0, bank_balance=200000, actor=self.actor,
            version=1, source_hash="a"*64)
        with self.assertRaises(ValidationError):
            bank_entries.void_unclaimed(other, self.actor, command)
        self.assertEqual(BankEntry.objects.filter(active_slot=True).count(), 2)

    def test_split_replay_and_reopened_balance(self):
        ar_a = self.create_receivable(self.a,"A","60000")
        ar_b = self.create_receivable(self.b,"B","50000")
        key = uuid4()
        first = self.part(self.a,"60000",ar_a,key)
        self.assertEqual(first.pk,self.part(self.a,"60000",ar_a,key).pk)
        with self.assertRaises(ValidationError):
            self.part(self.a,"61",ar_a,key)
        self.part(self.b,"40000",ar_b)
        with self.assertRaises(ValidationError):
            self.part(self.b,"0.01")
        self.assertEqual(BankClaim.objects.count(),2)
        self.assertEqual(SettlementFeedback.objects.filter(feedback_kind_code="COLLECTION").count(),2)
        for day in (NOV,date(2026,11,10)):
            settled = receivables.get_receivable(ar_a.pk,as_of=day)
            self.assertEqual((settled["balance"],settled["aging_bucket"],settled["overdue_days"]),("0.00","SETTLED",0))
        unpaid = receivables.get_receivable(ar_b.pk,as_of=date(2026,11,10))
        self.assertEqual((unpaid["balance"],unpaid["overdue_days"]),("10000.00",10))
        receivables.reverse_receivable(ar_a.pk,request_key="reverse",allocation_id=ar_a.movements.get().pk,
                                       amount="100",effective_on=date(2026,11,12))
        self.assertEqual(receivables.get_receivable(ar_a.pk,as_of=date(2026,11,13))["overdue_days"],13)

    def test_duplicate_and_failed_allocation(self):
        _, new = bank_entries.register(self.a.department_id,self.actor.pk,self.raw)
        self.assertFalse(new)
        with self.assertRaises(ValidationError):
            bank_entries.register(self.a.department_id,self.actor.pk,{**self.raw,"amount":"99"})
        self.assertEqual(BankEntry.objects.count(),1)
        small = self.create_receivable(self.a,"SMALL","1")
        with self.assertRaises(ValidationError):
            self.part(self.a,"2",small)
        self.assertFalse(BankClaim.objects.exists())
        self.assertFalse(SettlementFeedback.objects.filter(feedback_kind_code="COLLECTION").exists())
        self.part(self.a,"2")
        self.assertFalse(small.movements.exists())


class ConcurrentBankTests(ReceivableFixtures, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_brands_cannot_spend_the_same_remaining_cash(self):
        a, b = self.create_projects()
        actor = User.objects.create(username="bank-race")
        entry, _ = bank_entries.register(a.department_id, actor.pk, {
            "account_ref":"CNY-A", "bank_reference":"TX-RACE", "payer":"合成客户",
            "amount":"100.00", "occurred_at":"2020-10-01T08:00:00+08:00",
        })
        ready = Barrier(2)

        def claim_share(project):
            try:
                ready.wait(timeout=10)
                bank_entries.claim(entry.pk, project, "60.00", OCT, OCT, uuid4(), actor.pk)
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(claim_share, (a,b)), [True,False])
        self.assertEqual(str(entry.claims.get().amount), "60.00")
        self.assertEqual(SettlementFeedback.objects.filter(feedback_kind_code="COLLECTION").count(), 1)
