"""申请交付、催收余款和账户核对以原始凭据为准，迟到的重试不会重复记钱。"""
from datetime import date, timedelta
from uuid import uuid4
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from apps.core.models import User
from apps.finance import daily_models as dm
from apps.finance.invoice_models import Invoice
from apps.finance.services import daily_finance as daily
from apps.finance.services.bank_entries import register
from apps.finance.tests.test_receivables import OCT, ReceivableFixtures


class DailyFinanceTests(ReceivableFixtures,TestCase):
    def setUp(self):
        self.project,self.other=self.create_projects()
        self.user=User.objects.create(username="qa-f")
        self.manager=User.objects.create(username="qa-m")
        self.today=timezone.localdate()

    def test_request_return_issue_and_delivery(self):
        key=uuid4()
        args=(self.project,"测试购方","12.30",self.today,"邮件申请",key,self.manager)
        row=daily.request_invoice(*args)
        self.assertEqual(daily.request_invoice(*args).pk,row.pk)
        daily.advance_invoice(row,"return_request",1,self.user,note="请确认抬头")
        daily.advance_invoice(row,"resubmit",2,self.manager,changes={"buyer":"正确抬头","amount":"12.30","wanted_on":self.today})
        invoice=Invoice.objects.create(project=self.project,client=self.project.client,buyer_name="错误抬头",
            invoice_no="QA-INV",gross_amount="12.30",request_key="original",business_period_month=OCT,
            settlement_period_month=OCT,issued_on=self.today,status_code="CONFIRMED",confirmed_at=timezone.now())
        invoice.refresh_from_db()
        with self.assertRaises(ValidationError):
            daily.advance_invoice(row,"issue",3,self.user,invoice=invoice)
        invoice.buyer_name=row.buyer;invoice.save()
        daily.advance_invoice(row,"issue",3,self.user,invoice=invoice)
        with self.assertRaises(ValidationError):
            daily.advance_invoice(row,"deliver",4,self.manager,recipient="",channel="邮箱",note="模拟凭据")
        invoice.cancellation_on=self.today;invoice.save()
        with self.assertRaises(ValidationError):
            daily.advance_invoice(row,"deliver",4,self.manager,recipient="测试客户",channel="邮箱",note="模拟凭据")
        invoice.cancellation_on=None;invoice.save()
        daily.advance_invoice(row,"deliver",4,self.manager,recipient="测试客户",channel="邮箱",note="模拟凭据")
        self.assertEqual(list(row.events.order_by("pk").values_list("state",flat=True)),["REQUESTED","RETURNED","REQUESTED","ISSUED","DELIVERED"])
        self.assertEqual(Invoice.objects.count(),1)

    def test_collection_assignment_does_not_reduce_balance(self):
        row=self.create_receivable(self.project,"乙","10000")
        a=daily.contact(row,Decimal("10000"),self.user,self.manager,"assign","到期联系",self.today,None,uuid4(),0)
        key=uuid4()
        args=(row,Decimal("10000"),self.manager,self.manager,"follow","客户确认下周付款",self.today,self.today+timedelta(days=5),key,a.pk)
        b=daily.contact(*args)
        self.assertEqual(daily.contact(*args).pk,b.pk)
        self.assertFalse(row.movements.exists())
        with self.assertRaises(ValidationError):
            daily.contact(row,Decimal(0),self.manager,self.manager,"follow","已结清",self.today,None,uuid4(),b.pk)

    def test_cash_unclaimed_receipt_partial_payment_and_late_posting(self):
        dept=self.project.department_id;day=date(2020,1,2)
        receipt,created=register(dept,self.user.pk,{"account_ref":"QA","bank_reference":"CREDIT","payer":"付款方",
            "occurred_at":"2020-01-02T00:05:00+08:00","amount":"100.17"})
        self.assertTrue(created)
        daily.debit(dept,"qa","FEE",day,"30.08","模拟手续费",self.user)
        daily.debit(dept,"qa","FEE",day,"30.08","模拟手续费",self.user)
        def report():
            return daily.day_result(Decimal("10.00"),Decimal("80.19"),*daily.day_sources("QA",day,day))
        t=report()
        self.assertEqual((t["closing"],t["difference"]),(Decimal("80.09"),Decimal(".10")))
        with self.assertRaises(ValidationError):
            daily.save_day("QA",day,dept,self.user,0,"",t)
        saved=daily.save_day("QA",day,dept,self.user,0,"银行入账待查",t)
        daily.debit(dept,"qa","LATE",day,"0.50","补登凭据",self.user)
        self.assertNotEqual(saved.source_hash,report()["source_hash"])
        with self.assertRaises(ValidationError):
            daily.save_day("QA",day,dept,self.user,0,"旧页面",t)
        self.assertEqual(dm.CashDebit.objects.count(),2)
