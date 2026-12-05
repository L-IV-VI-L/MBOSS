"""验证项目利润计提、财务逐笔归月、工资去重和跨部门读写边界。"""
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import CommissionCostAssignment
from apps.finance.services import commission_costs
from apps.finance.settings_declaration import RESOURCE
from apps.finance.tests.commission_cost_data import seed_profit
from apps.hr.services.employee_costs import confirm_employee_month_cost, prepare_employee_month_cost
from apps.hr.services.payroll import (FeedbackSource, confirm_payroll_gross, confirm_payroll_net, create_payroll_batch,
    payroll_amounts, prepare_payroll, record_payment_feedback, record_tax_feedback)
from apps.hr.services.payroll_inputs import confirm_social_input, record_social_input
from apps.hr.services.performance_inputs import performance_input_sources_need_review
from apps.hr.models import Employee
from apps.hr.tests.test_custom_commission_month import END, MONTH, confirmed, wages
from apps.hr.tests import test_performance_inputs as inputs_fixture
from apps.org.models import Department
from apps.pm.services.allocations import _latest_cost, confirm_labor_allocation_batch
from apps.pm.services.month_results import confirm_month_result, month_result_source_reviews, record_month_result
from apps.pm.tests import test_month_results as closing_fixture
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CommissionCostTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        inputs_fixture.PerformanceInputTests.setUpTestData.__func__(cls)
        cls.item, cls.result, cls.selection = seed_profit(cls)

    def test_reassign_month_recloses_without_recursive_commission(self):
        item, project = self.item, self.item.member.project_id
        self.assertEqual(self.result.precommission_profit, Decimal("10000"))
        self.assertIsNone(commission_costs.snapshot(project, MONTH))
        first = commission_costs.assign(item, MONTH, 0, "", None)
        self.assertEqual(commission_costs.assign(item, MONTH, 0, "", None).pk, first.pk)
        result = confirm_month_result(record_month_result(**self.selection, supersedes_id=self.result.pk,
            correction_reason="采用本业绩月利润提成").pk)
        self.assertEqual((result.precommission_profit, result.profit_amount, result.labor_cost),
                         tuple(map(Decimal, ("10000", "9000", "1030"))))
        self.assertEqual(confirmed(self.room_member).pk, item.pk)
        self.assertFalse(performance_input_sources_need_review(item.performance_input_id))
        with self.assertRaises(ValidationError):
            commission_costs.assign(item, END, 1, "", None)
        second = commission_costs.assign(item, END, 1, "财务确认归入十二月", None)
        self.assertEqual(second.supersedes_id, first.pk)
        with self.assertRaises(ValidationError):
            commission_costs.assign(item, MONTH, 0, "", None)
        self.assertEqual(commission_costs.snapshot(project, END)["total"], "1000.00")
        self.assertIsNone(commission_costs.snapshot(project, MONTH))
        self.assertIn("COMMISSION_MONTH_CHANGED", [r["code"] for r in month_result_source_reviews([result.pk])[result.pk]])
        corrected = confirm_month_result(record_month_result(**self.selection, supersedes_id=result.pk,
            correction_reason="结转十二月成本").pk)
        self.assertEqual((corrected.labor_cost, corrected.profit_amount), (Decimal("30"), Decimal("10000")))
        self.assertEqual(result.profit_amount, Decimal("9000"))
        self.assertEqual(CommissionCostAssignment.objects.count(), 2)

        # 目的月份也按正式结款、普通人工与财务归属原单完成月结。
        dest = SimpleNamespace(project=self.projects[0], department=self.projects[0].department, month=END,
                               next_month=END.replace(year=2027, month=1))
        closing = closing_fixture.MonthResultTests
        dec_receipt = closing._settlement(dest, feedback_key="dec-settle", financial_record_key="dec-settle",
            source_record_key="dec-settle", settlement_amount="10030.00",
            occurred_at=datetime(2026,12,12,tzinfo=timezone.get_default_timezone()))
        dec_cost = closing._employee_cost(dest, Employee.objects.create(full_name="十二月原有人工"), "30.00")
        dec_labor = confirm_labor_allocation_batch(closing._cost_share(dest, dec_cost, code="dec-labor").pk)
        dest_result = confirm_month_result(record_month_result(**{**self.selection, "period_month":END,
            "allocation_batch_id":dec_labor.pk, "settlement_feedback_ids":[dec_receipt.pk]}).pk)
        self.assertEqual((dest_result.labor_cost,dest_result.precommission_profit,dest_result.profit_amount),
            (Decimal("1030"),Decimal("9000"),Decimal("9000")))
        self.assertEqual(dest_result.calculation_snapshot["profit_commissions"]["assignment_ids"],[second.pk])

    def test_payment_month_and_payroll_cost_exclusion(self):
        item = self.item
        batch = create_payroll_batch(batch_code="PROFIT-WAGE", period_month=MONTH, business_period_start=MONTH,
                                     business_period_end=END)
        wage = confirm_payroll_gross(prepare_payroll(batch_id=batch.pk, employment_id=self.host.pk,
            attendance_id=wages(self.host).pk, performance_ids=[item.pk]).pk)
        self.assertEqual(payroll_amounts(wage)["gross_amount"], "6000.00")
        social = confirm_social_input(record_social_input(employee_id=self.host.employee_id, period_month=MONTH,
            source_system_code="FINANCE", source_record_key="paid-social", source_version_key="1",
            personal_amount="0", employer_amount="0").pk)
        cost = confirm_employee_month_cost(prepare_employee_month_cost(employee_id=self.host.employee_id,
            period_month=MONTH, payroll_record_ids=[wage.pk], social_input_id=social.pk).pk)
        self.assertEqual(_latest_cost(cost, MONTH, None), Decimal("5000"))
        rule = commission_costs.assign(item, END, 0, "", None)
        self.assertIsNone(rule.payment_id)
        tax = record_tax_feedback(payroll_id=wage.pk, gross_fingerprint=wage.gross_fingerprint, tax_amount="0",
                                  source=FeedbackSource("FINANCE","profit-tax","1"))
        net = confirm_payroll_net(wage.pk, tax_input_id=tax.pk, social_input_id=social.pk,
                                  personal_social_amount="0", social_allocation_note="已核对")
        payment = record_payment_feedback(payroll_id=net.pk, payment_status_code="PAID", payment_amount="6000",
            occurred_at=datetime(2027,1,20,10,tzinfo=timezone.get_default_timezone()),
            source=FeedbackSource("FINANCE","profit-paid","1"))
        self.assertEqual(commission_costs.latest_payment(item).pk, payment.pk)
        self.assertEqual(commission_costs.snapshot(item.member.project_id, END)["total"], "1000.00")
        second = commission_costs.assign(item,MONTH,1,'归回业绩月',None)
        self.assertEqual(second.payment_id,payment.pk)
        record_payment_feedback(payroll_id=net.pk, payment_status_code='PAID', payment_amount='6000',
            occurred_at=datetime(2027,2,1,10,tzinfo=timezone.get_default_timezone()),
            source=FeedbackSource('FINANCE','profit-paid','2'), supersedes_id=payment.pk, correction_reason='核对实际付款日期')
        admin = User.objects.create_superuser('cost-history',PASSWORD,must_change_password=False)
        synchronize_catalog(get_catalog(),publish_workbench=True,enable_workbench=True)
        sign_in(self.client,admin.username)
        original = self.client.get(f'/api/finance/settings/commission-costs/{item.pk}/').json()
        self.assertEqual(original['payment_month'],'2027-02')
        self.assertEqual([(r['cost_month'],r['payment_month']) for r in original['history']],
                         [('2026-11','2027-01'),('2026-12',None)])

    def test_finance_original_and_department_scope(self):
        catalog = get_catalog()
        admin = User.objects.create_superuser("cost-admin", PASSWORD, must_change_password=False)
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        department = self.projects[0].department
        outsider = Department.objects.create(code="outside-cost", name="其他部门")
        url = "/api/finance/settings/commission-costs/"
        for name, scope, allowed in (("finance-cost", department, True), ("outside-cost", outsider, False)):
            operator = create_operator(admin=admin, catalog=catalog, username=name, password=PASSWORD,
                department=scope, department_ids=(scope.pk,), rights={RESOURCE:"view assign_cost_month"}, menus={RESOURCE})
            client = Client(enforce_csrf_checks=True)
            sign_in(client,operator.username)
            page = client.get(url)
            self.assertEqual(page.status_code,200,page.content)
            self.assertEqual(page.json()["count"],int(allowed))
            entry = url + str(self.item.pk) + "/"
            data = {"cost_month":"2026-12", "revision":0}
            if allowed:
                self.assertIsNone(page.json()["results"][0]["payment_month"])
                self.assertEqual(submit(client,entry,{**data,"cost_month":"2026-15"}).status_code,400)
                self.assertEqual(submit(client,entry,data).status_code,204)
                self.assertEqual(submit(client,entry,data).status_code,204)
                opened = client.get(entry)
                self.assertEqual(opened.status_code, 200, opened.content)
                detail = opened.json()
                self.assertEqual((detail["performance_month"],detail["cost_month"],detail["amount"]),
                                 ("2026-11","2026-12","1000.00"))
                self.assertEqual(len(detail["history"]),1)
                self.assertEqual(client.get(url,{"cost_month":"2026-12"}).json()["count"],1)
                self.assertEqual(client.get(url,{"cost_month":"2026-11"}).json()["count"],0)
            else:
                self.assertIn(client.get(entry).status_code,(403,404))
                self.assertIn(submit(client,entry,data).status_code,(403,404))
