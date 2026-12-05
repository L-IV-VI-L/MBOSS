from datetime import date
from decimal import Decimal

from django.test import TestCase, override_settings

from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.manual_expense_declaration import RESOURCE
from apps.finance.models import ManualExpense, ReimbursementPaymentLine
from apps.finance.services import manual_expenses
from apps.finance.services.operating_expense_sources import collect_expense_evidence
from apps.finance.tests import test_manual_expenses, test_reimbursement_payments, test_workbench
from apps.pm.services.close_review import ClosingSources, month_versions
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ManualPaymentMatchTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    do = test_reimbursement_payments.ReimbursementPaymentTests.do
    prepare = test_reimbursement_payments.ReimbursementPaymentTests.prepare
    post = test_manual_expenses.ManualExpenseTests.post
    detail = test_manual_expenses.ManualExpenseTests.detail
    url_base = "/api/finance/manual-expenses/"
    month = date(2026,9,1)

    def originals(self):
        path = self.prepare()
        self.do(path,"pay_line","cash",test_reimbursement_payments.ReimbursementPaymentTests.pay(1,"100","BANK-A","2026-09-06"))
        self.facts = dict(bearer_code="PROJECT", project_id=self.projects[0].pk, period_month="2026-09-01",
                          expense_subject="TRAVEL", project_detail="TRAVEL", amount="100.00", source_reference="出差回单")
        self.post("", {**self.facts, "entity_name":"合成公司","voucher_no":"手录凭据-01","voucher_line":3,"request_key":"manual"})
        self.manual = ManualExpense.objects.get()
        self.payment = ReimbursementPaymentLine.objects.get()
        self.command(self.manual,"confirm","post-manual")

    def command(self, row, action, key, **fields):
        data = {"action_version":self.detail(row.pk)["action_version"], "request_key":key, **fields}
        self.post(f"{row.pk}/{action}/",data)
        return data

    def project_costs(self):
        version = month_versions(self.month).get(project=self.projects[0])
        return [f.amount for f in ClosingSources(version,self.month).expenses]

    def test_link_and_unlink_take_effect_on_confirmation_and_preserve_history(self):
        self.originals()
        self.assertEqual(self.project_costs(), [Decimal("100.00")]*2)
        url = f"{self.manual.pk}/match_payment/"
        found = self.client.get(self.url_base+url).json()["options"]
        self.assertEqual([item["id"] for item in found], [self.payment.pk])
        self.assertIn("BANK-A",found[0]["label"])
        data = self.command(self.manual,"match_payment","link",reimbursement_payment_id=self.payment.pk,correction_reason="同一差旅付款")
        self.post(url,data)
        self.post(url,{**data,"request_key":"old"},400)
        self.assertEqual(self.project_costs(), [Decimal("100.00")]*2)
        draft = ManualExpense.objects.get(supersedes=self.manual)
        self.command(draft,"confirm","accept")
        self.assertEqual(self.project_costs(), [Decimal("100.00")])
        report = lambda payments: collect_expense_evidence(period_month=self.month,reimbursements=payments,
            manual_versions=manual_expenses.rows(),map_item=lambda *unused:"TRAVEL")
        actual, = report([self.payment])
        self.assertEqual((actual.source_id,actual.amount,actual.linked_manual_ids),(self.payment.pk,Decimal("100"),(draft.pk,)))
        hidden, = report([])
        self.assertIsNone(hidden.amount)
        self.assertIn("linked_payment_needs_review",hidden.issues)
        self.assertEqual(self.detail(self.manual.pk)["status_code"],"SUPERSEDED")
        # 更正文案保留关联；改变费用主体数据须先显式解除。
        self.post(f"{draft.pk}/revise/",{**self.facts,"amount":"99","correction_reason":"金额复核","request_key":"wrong",
                  "action_version":self.detail(draft.pk)["action_version"]},400)
        self.command(draft,"revise","note",**{**self.facts,"source_reference":"银行已核对"} ,correction_reason="补全说明")
        note = ManualExpense.objects.get(supersedes=draft)
        self.assertEqual(note.reimbursement_payment_id,self.payment.pk)
        self.command(note,"confirm","confirm-note")
        self.command(note,"match_payment","unlink",reimbursement_payment_id=None,correction_reason="核实为独立凭据")
        self.assertEqual(self.project_costs(), [Decimal("100.00")])
        restored = ManualExpense.objects.get(supersedes=note)
        self.command(restored,"confirm","restore")
        self.assertEqual(self.project_costs(), [Decimal("100.00")]*2)
        self.assertIn("BANK-A",self.detail(draft.pk)["payment_reference_label"])

    def test_conflicting_identity_and_missing_payment_access(self):
        self.originals()
        self.command(self.manual,"match_payment","link",reimbursement_payment_id=self.payment.pk,correction_reason="核对回单")
        linked = ManualExpense.objects.get(supersedes=self.manual)
        for index,change in enumerate(({},{"expense_subject":"SALES_OTHER"},{"entity_name":"另外公司"},{"period_month":"2026-08-01"},
                                       {"project_id":self.projects[1].pk},{"amount":"98.00"},{"project_detail":"OTHER"},
                                       {"expense_subject":"BENEFITS"}),1):
            self.post("",{**self.facts,"entity_name":"合成公司","voucher_no":str(index),"voucher_line":1,"request_key":"test-"+str(index),**change})
            other = ManualExpense.objects.get(voucher_no=str(index))
            url = f"{other.pk}/match_payment/"
            details = self.detail(other.pk)
            self.assertEqual(self.client.get(self.url_base+url).json()["options"],[])
            self.post(url,{"action_version":details["action_version"],"request_key":"pick-"+str(index),
                           "correction_reason":"选取回单","reimbursement_payment_id":self.payment.pk},400 if index==1 else 403)
        actor = create_operator(admin=self.admin,catalog=get_catalog(),username="manual_without_payments",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),menus=(RESOURCE,),
            rights={RESOURCE:"view revise confirm","pm.project":"view"})
        sign_in(self.client,actor.username,PASSWORD)
        restricted = self.detail(linked.pk)
        self.assertNotIn("payment_reference_label",restricted)
        self.assertNotIn("reimbursement_payment_id",restricted)
        self.assertFalse(restricted.get("actions"))
        self.assertEqual(self.client.get(self.url_base+f"{linked.pk}/match_payment/").status_code,403)
        self.post(f"{linked.pk}/confirm/",{"action_version":"stale","request_key":"blocked"},403)
        catalog = get_catalog()
        readable = {field.key for field in catalog.resources["finance.reimbursement"].fields} - {"payment_reference"}
        restricted_finance = create_operator(admin=self.admin,catalog=catalog,username="manual_payment_hidden_ref",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),menus=(RESOURCE,),
            rights={RESOURCE:"view revise confirm","finance.reimbursement":"view","pm.project":"view"},
            read_fields={"finance.reimbursement":readable})
        sign_in(self.client,restricted_finance.username,PASSWORD)
        fields = self.detail(linked.pk)
        self.assertNotIn("reimbursement_payment_id",fields)
        self.assertNotIn("payment_reference_label",fields)
        self.assertNotIn("confirm", fields.get("actions",[]))
        self.assertEqual(self.client.get(self.url_base+f"{linked.pk}/match_payment/").status_code,403)
