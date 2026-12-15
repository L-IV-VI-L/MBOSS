"""正式月结核对多人工批次、实际费用、跨月收入与更正后来源的可回查性。"""
from datetime import date
from decimal import Decimal

from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.models import Employee
from apps.pm.models import MonthResult
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.tests import test_month_results
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CloseReviewWorkbenchTests(TestCase):
    fixture = test_month_results.MonthResultTests
    month, next_month = fixture.month, fixture.next_month
    _project = classmethod(fixture._project.__func__)
    _settlement = fixture._settlement
    _expense = fixture._expense
    _employee_cost = fixture._employee_cost

    @classmethod
    def setUpTestData(cls):
        test_month_results.MonthResultTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.user = User.objects.create_superuser("closer", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client,self.user.username).status_code,200)
        self.url = "/api/pm/close-reviews/"
        self.command = f"{self.url}{self.version.pk}/close_month/"

    def labor(self, key, amount):
        cost = self._employee_cost(Employee.objects.create(full_name=key), amount)
        return confirm_labor_allocation_batch(record_labor_allocation_batch(
            batch_code=key, period_month=self.month, rule_version="checked", coverage_code="COMPANY",
            sources=[{"employee_month_cost_id":cost.pk,"personnel_group_code":"HOST","basis_note":"成本归属已核对",
                      "destinations":[{"project_id":self.project.pk,"allocated_amount":amount}]}]).pk)

    def preview(self):
        response = self.client.get(self.url, {"period_month":"2026-11"})
        self.assertEqual(response.status_code,200,response.content)
        return next(r for r in response.json()["results"] if r["id"] == self.version.pk)

    def post(self, args, expected):
        response = submit(self.client,self.command,args)
        self.assertEqual(response.status_code,expected,response.content)

    def test_month_workspace_options_do_not_cross_month_department_or_resource(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.org.models import Department
        from apps.pm.models import ProjectVersion
        params = {"period_month": "2026-11"}
        options = self.url + "workspace-projects/"
        self._settlement()
        self.labor("月结工作区人工", "50")
        self.post({**params, "source_digest": self.preview()["source_digest"], "cost_scope": "CHECKED",
                   "sales_treatment": "INCLUDE"}, 204)
        result = MonthResult.objects.get(project=self.project)
        outside = Department.objects.create(name="其他项目部", code="ws-other")
        ProjectVersion.objects.filter(pk=self.other_version.pk).update(department=outside)
        reviewer = create_operator(admin=self.user, catalog=get_catalog(), username="ws_reviewer", password=PASSWORD,
            department=self.department, department_ids=[self.department.pk], rights={"pm.close_review": "view"},
            menus={"pm.close_review"}, read_fields={"pm.close_review": {"id", "period_month", "project_name"}})
        sign_in(self.client, reviewer.username)
        visible = self.client.get(options, params).json()
        self.assertEqual(visible["projects"], [{"review": self.version.pk, "name": self.version.project_name_snapshot}])
        self.assertEqual(self.client.get(options, {"period_month":"2026-10"}).json()["projects"], [])
        reader = create_operator(admin=self.user, catalog=get_catalog(), username="ws_result", password=PASSWORD,
            department=self.department, department_ids=[self.department.pk], rights={"pm.month_result":"view"},
            menus={"pm.month_result"}, read_fields={"pm.month_result":{"id","period_month","project_id"}})
        sign_in(self.client, reader.username)
        self.assertEqual(self.client.get(options, params).status_code, 403)
        only_result = self.client.get("/api/pm/month-results/workspace-projects/", params).json()
        self.assertEqual(only_result, {"available":["pm.month_result"],
            "projects":[{"result":result.pk, "project_id":self.project.pk}]})

    def test_manager_sales_total_is_reference_and_equal_value_vouchers_are_both_adopted(self):
        from apps.core.tests.workbench_role_fixtures import create_operator

        self.labor("SALES-CLOSE", "1000")
        self._settlement(settlement_amount="12000")
        bills = [
            self._expense(expense_key=key, source_record_key=key, amount="500")
            for key in ("promotion-one","promotion-two")
        ]
        url = f"{self.url}{self.version.pk}/"
        params = {"period_month":"2026-11"}
        initial = self.client.get(url, params).json()
        self.assertNotIn("manager_sales_report", initial)
        self.project.sales_reports.create(project_version=self.version, period_month=self.month, revision_no=1,
            sales_expense="1000", source_reference="核对本月两张推广凭据", submitted_by=self.user, request_key="sales-ref")
        detail = self.client.get(url, params).json()
        self.assertEqual(detail["manager_sales_report"], {"amount":"1000.00", "revision":1, "reference":"核对本月两张推广凭据"})
        self.assertEqual(initial["source_digest"], detail["source_digest"])
        selected = {**params, "source_digest":detail["source_digest"], "sales_treatment":"INCLUDE",
                    "sales_expense_ids":[row.pk for row in bills]}
        preview = submit(self.client, url+"preview/", selected)
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["amounts"]["profit_amount"], "10000.00")
        self.post({**selected, "cost_scope":"CHECKED"}, 204)
        result = MonthResult.objects.get()
        self.assertEqual(result.sales_expense, Decimal("1000.00"))
        self.assertEqual(set(result.sources.filter(component_code="SALES_COST").values_list("expense_input_id",flat=True)),
                         {row.pk for row in bills})
        closer = create_operator(admin=self.user,catalog=get_catalog(),username="sales-restricted",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights={"pm.close_review":"view"},menus={"pm.close_review"})
        reader = Client(enforce_csrf_checks=True)
        sign_in(reader, closer.username)
        restricted = reader.get(url, params)
        self.assertEqual(restricted.status_code,200)
        self.assertNotIn("manager_sales_report",restricted.json())
        partial = create_operator(admin=self.user,catalog=get_catalog(),username="sales-amount-reader",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights={"pm.close_review":"view","pm.project":"view"},
            menus={"pm.close_review"},read_fields={"pm.project":{"expense_month","sales_expense"}})
        reader = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(reader,partial.username).status_code,200)
        self.assertEqual(reader.get(url,params).json()["manager_sales_report"],{"amount":"1000.00"})

    def test_cost_preview_uses_current_sources_without_creating_any_month_result(self):
        from apps.pm.models import MonthResultSource
        self.labor("ESTIMATE", "360")
        income = self._settlement(recognized_income_amount="1000")
        expense = self._expense(amount="80")
        url = f"{self.url}{self.version.pk}/"
        detail = self.client.get(url, {"period_month":"2026-11"}).json()
        self.assertTrue(detail["can_preview_amounts"])
        data = dict(period_month="2026-11", source_digest=detail["source_digest"],
                    sales_treatment="EXCLUDE", sales_expense_ids=[expense.pk])
        def estimate(payload, status=200):
            response = submit(self.client, url+"preview/", payload)
            self.assertEqual(response.status_code,status,response.content)
            return response.json()
        amounts = estimate(data)["amounts"]
        self.assertEqual(amounts, dict(selected_income_amount="1000.00", business_cost="0.00", labor_cost="360.00",
                                      management_cost="0.00", sales_expense="80.00", total_cost="360.00", profit_amount="640.00"))
        included = estimate({**data,"sales_treatment":"INCLUDE"})["amounts"]
        self.assertEqual(included["profit_amount"],"560.00")
        for invalid in ({"cost_scope":"CHECKED"}, {"total_cost":"0"}, {"sales_expense_ids":[]},
                        {"management_expense_ids":[expense.pk]}):
            estimate({**data,**invalid},400)
        self._settlement(recognized_income_amount="1020",source_version_key="2",supersedes_id=income.pk,
                         correction_reason="本月结算更正")
        estimate(data,400)
        self.assertFalse(MonthResult.objects.exists())
        self.assertFalse(MonthResultSource.objects.exists())
        data.update(source_digest=self.preview()["source_digest"], sales_treatment="INCLUDE")
        updated = estimate(data)["amounts"]
        self.post({**data,"cost_scope":"CHECKED"},204)
        frozen = MonthResult.objects.get()
        self.assertEqual(updated,{key:format(getattr(frozen,key),".2f") for key in updated})
        self.assertEqual(updated["profit_amount"],"580.00")

    def test_finance_registers_base_and_rate_once_and_project_gsv_revision_reopens_cost(self):
        from apps.pm.models import MonthlyFinanceInput
        from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
        from apps.pm.services.month_results import month_result_source_reviews
        self.labor("COST-ENTRY", "360")
        self._settlement(settlement_amount="100000", recognized_income_amount="98000")
        url = f"{self.url}{self.version.pk}/"
        data = dict(period_month="2026-11", base_cost="3000", expense_percent="2",
                    finance_version=0, cost_reference="十一月基础成本及品牌支出约定")
        for attempt in range(2):
            response = submit(self.client, url+"register_cost/", data)
            self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(MonthlyFinanceInput.objects.filter(project=self.project).count(), 1)
        missing = self.client.get(url, {"period_month":"2026-11"}).json()
        self.assertNotIn("close_month", missing["actions"])
        self.assertIn("项目 GSV", missing["source_issue"])
        def metric(amount, revision):
            source = record_monthly_metric(project_id=self.project.pk, project_version_id=self.version.pk, period_month=self.month,
                source_system_code="BRAND_STATEMENT", source_record_key="brand-cost-month", source_version_key=str(revision),
                source_line_key="ROOT", live_duration_seconds=None, input_manifest={"basis":"品牌月账单"}, final_gsv=amount,
                gsv_confirmation_note="品牌已确认")
            return confirm_monthly_metric(source.pk)
        original = metric("250000", 1)
        detail = self.client.get(url, {"period_month":"2026-11"}).json()
        self.assertEqual((detail["cost_entry"]["expense_percent"], detail["cost_entry"]["variable_cost"],
                          detail["cost_entry"]["total_cost"]), ("2", "5000.00", "8000.00"))
        self.post(dict(period_month="2026-11", source_digest=detail["source_digest"], sales_treatment="INCLUDE",
                       cost_scope="CHECKED"), 204)
        frozen = MonthResult.objects.get()
        self.assertEqual(frozen.business_cost, Decimal("8000.00"))
        line = frozen.sources.get(component_code="BUSINESS_COST")
        self.assertEqual(line.basis_snapshot["cost_metric_id"], original.pk)
        self.assertEqual(line.basis_snapshot["proportional_cost"], "5000.00")
        metric("260000", 2)
        self.assertIn("COST_GSV_REVISED", [r["code"] for r in month_result_source_reviews([frozen.pk])[frozen.pk]])
        self.assertEqual(submit(self.client, url+"register_cost/", {**data, "expense_percent":"3"}).status_code, 400)

    def test_cost_read_and_register_rights_are_separate(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        reader=create_operator(admin=self.user, catalog=get_catalog(), username="cost_input_reader", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), rights={"pm.close_review":"view"}, menus=("pm.close_review",))
        sign_in(self.client, reader.username)
        row=self.preview()
        self.assertNotIn("register_cost",row["actions"])
        response=submit(self.client, f"{self.url}{self.version.pk}/register_cost/",dict(period_month="2026-11", base_cost="3000",
                expense_percent="2",finance_version=0,cost_reference="只读账号"))
        self.assertEqual(response.status_code,403)

    def test_finance_labor_report_reconciles_project_months_across_pages_and_revisions(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.org.models import Department
        from apps.pm.models import ProjectVersion
        url = "/api/finance/project-labor/"
        def report(**params):
            response = self.client.get(url,{"period_month":"2026-11", "page_size":"1", **params})
            self.assertEqual(response.status_code,200,response.content)
            return response.json()
        self.assertEqual(report()["totals"],{})
        def close(key,cost,income):
            self.labor(key,cost)
            fact = self._settlement(feedback_key=key, financial_record_key=key, source_record_key=key,
                                    recognized_income_amount=income)
            args = dict(period_month="2026-11", source_digest=self.preview()["source_digest"],
                        cost_scope="CHECKED", sales_treatment="EXCLUDE")
            self.post(args,204)
            return fact,args
        close("REPORT-A","360","1000")
        self.project,self.version = self.other,self.other_version
        self.command = f"{self.url}{self.version.pk}/close_month/"
        original,args = close("REPORT-B","40","0")
        a,b = report(),report(page="2")
        self.assertEqual(a["count"],2)
        self.assertEqual(a["results"][0]["labor_percent"],"36.00")
        self.assertIsNone(b["results"][0]["labor_percent"])
        self.assertEqual(a["totals"],dict(labor_cost="400.00",selected_income_amount="1000.00",labor_percent="40.00"))
        self.assertEqual(a["totals"],b["totals"])
        self.assertEqual(report(period_month="2026-12")["count"],0)
        self._settlement(feedback_key="REPORT-B", financial_record_key="REPORT-B", source_record_key="REPORT-B",
                         recognized_income_amount="100",source_version_key="2",supersedes_id=original.pk,correction_reason="补核收入")
        b = report(page="2")
        self.assertTrue(b["results"][0]["requires_source_review"])
        self.assertEqual(b["totals"],dict(labor_cost="400.00",selected_income_amount=None,labor_percent=None))
        self.post({**args,"source_digest":self.preview()["source_digest"],"change_reason":"采用已核对收入",
                   "base_result_id":b["results"][0]["id"]},204)
        self.assertEqual(report()["totals"]["labor_percent"],"36.36")
        self.assertEqual(report(page="2")["results"][0]["revision_no"],2)
        limited = create_operator(admin=self.user,catalog=get_catalog(),username="labor_income_only",password=PASSWORD,
            department=self.department,department_ids=(self.department.pk,),rights={"finance.project_labor":"view","pm.month_result":"view"},
            menus={"finance.project_labor"},read_fields={"pm.month_result":{"period_month","selected_income_amount"}})
        sign_in(self.client,limited.username)
        visible = report()
        self.assertEqual(visible["totals"],{"selected_income_amount":"1100.00"})
        self.assertNotIn("labor_percent",visible["results"][0])
        self.assertNotIn("labor_cost",visible["results"][0])
        self.assertNotIn("project_name",visible["results"][0])
        outside = Department.objects.create(code="other-report", name="其他月结部门")
        ProjectVersion.objects.filter(pk=self.other_version.pk).update(department=outside)
        scoped = report()
        self.assertEqual(scoped["count"],1)
        self.assertEqual(scoped["totals"],{"selected_income_amount":"1000.00"})

    def test_full_sources_replay_and_correction_freeze_project_month(self):
        first, second = self.labor("WB-A","360"), self.labor("WB-B","40")
        income = self._settlement(recognized_income_amount="1000")
        expense = self._expense(amount="80")
        preview = self.preview()
        self.assertIn("settlement-A",preview["income_basis"])
        self.assertIn("finance-expense-A",preview["expense_basis"])
        self.assertEqual(preview["labor_basis"],f"#{first.pk}、#{second.pk}")
        data = dict(period_month="2026-11-01",source_digest=preview["source_digest"],cost_scope="CHECKED",sales_treatment="INCLUDE")
        self.post(data,400)
        data["business_expense_ids"] = [expense.pk]
        self.post({**data,"management_expense_ids":[expense.pk]},400)
        self.post(data,204)
        self.post(data,204)
        original = MonthResult.objects.get()
        self.assertEqual(original.profit_amount,Decimal("520"))
        self.assertEqual(original.labor_cost,Decimal("400"))
        self.assertEqual(original.sources.filter(labor_allocation__isnull=False).count(),2)
        self.assertEqual(original.calculation_snapshot["inputs"]["additional_labor_batch_ids"],[second.pk])
        detail = self.client.get(f"/api/pm/month-results/{original.pk}/").json()
        self.assertIn("finance-expense-A",str(detail["sections"]))
        self._settlement(recognized_income_amount="1020",source_version_key="2",supersedes_id=income.pk,
                         correction_reason="结算补入20")
        self.post(data,400)
        renewed = self.preview()
        self.post({**data,"source_digest":renewed["source_digest"],"base_result_id":original.pk,"change_reason":"按新结算复核"},204)
        original.refresh_from_db()
        self.assertEqual(original.profit_amount,Decimal("520"))
        historic = self.client.get(f"/api/pm/month-results/{original.pk}/")
        self.assertEqual(historic.status_code,200)
        amounts = next(s["rows"][0] for s in historic.json()["sections"] if s["title"] == "本版确认时的项目金额（元）")
        self.assertEqual(Decimal(str(amounts["profit_amount"])),Decimal("520"))
        self.assertEqual(MonthResult.objects.get(supersedes=original).profit_amount,Decimal("540"))
        self.assertEqual(MonthResult.objects.filter(period_month=date(2026,12,1)).count(),0)

    def test_expense_classification_rechecks_current_shares_and_preserves_old_breakdown(self):
        from apps.pm.services.expense_allocation import confirm_expense_allocation, record_expense_allocation
        self.labor("RENT-CLOSE", "360")
        self._settlement(recognized_income_amount="1000")
        direct = self._expense(amount="50")
        shared = self._expense(expense_key="rent-shared", project_id=None, assignment_code="SHARED", amount="100",
            source_record_key="RENT-SHARED",allocation_basis="两项目使用面积",allocation_rule_version="1")
        url = f"{self.url}{self.version.pk}/"
        month = {"period_month":"2026-11"}
        self.assertEqual(self.client.get(url).status_code,400)
        self.assertEqual(self.client.get(url, {**month,"extra":"x"}).status_code,400)
        def allocate(amount, key, **kwargs):
            return confirm_expense_allocation(record_expense_allocation(expense_input_id=shared.pk,
                shares=[{"project_id":self.project.pk,"amount":amount},{"project_id":self.other.pk,"amount":"50"}],
                basis="财务核定本次份额", request_key=key, **kwargs).pk)
        first = allocate("30","split-r1")
        before = self.client.get(url,month).json()
        self.assertNotIn("expense_lines",self.preview())
        lines = before["expense_lines"]
        self.assertEqual([(r["id"],r["assignment"],r["category"],r["amount"]) for r in lines],
                         [(direct.pk,"直接项目","租金","50.00"),(shared.pk,"共享分摊","租金","30.00")])
        data = {"period_month":self.month.isoformat(),"source_digest":before["source_digest"],"cost_scope":"CHECKED",
                "sales_treatment":"INCLUDE","management_expense_ids":[direct.pk,shared.pk]}
        self.post(data,204)
        original = MonthResult.objects.get()
        def totals(result):
            detail = self.client.get(f"/api/pm/month-results/{result.pk}/").json()
            return next(section["rows"] for section in detail["sections"] if section["title"]=="本版管理费用按科目汇总（元）")
        self.assertEqual(totals(original),[{"cost_category":"租金","direct_amount":"50.00",
                                             "shared_amount":"30.00","category_total":"80.00"}])
        allocate("40","split-r2",supersedes_id=first.pk,correction_reason="补核面积")
        self.post({**data,"base_result_id":original.pk,"change_reason":"按新版份额"},400)
        updated = self.client.get(url,month).json()
        self.assertEqual(updated["expense_lines"][1]["amount"],"40.00")
        self.post({**data,"base_result_id":original.pk,"change_reason":"按新版份额","source_digest":updated["source_digest"]},204)
        self.assertEqual(totals(MonthResult.objects.get(supersedes=original))[0]["category_total"],"90.00")
        self.assertEqual(totals(original)[0]["category_total"],"80.00")

    def test_reimbursement_enters_only_actual_payment_month_and_fixed_category(self):
        from apps.finance.models import Reimbursement, ReimbursementPaymentLine
        from apps.finance.tests.test_workbench_actions import FinancialActionTests
        from apps.hr.models import Assignment
        from apps.hr.services.employment import AssignmentDetails, hire_employee

        job = hire_employee(full_name="月结报销经办人", employee_no="F04-CLOSE", hired_on=self.month,
                            assignment=AssignmentDetails(self.department.pk, "运营", Assignment.EmploymentType.REGULAR))
        self.labor("PAID-CLOSE", "360")
        self._settlement(recognized_income_amount="1000")
        url = "/api/finance/reimbursements/"
        body = dict(company_name="合成主体", department_id=self.department.pk, applicant_id=job.employee_id,
                    voucher_no="PAY-TO-CLOSE", reimbursement_date="2026-11-01", attachment_count=0, request_key="close-exp",
                    lines=[dict(category_code="MANAGEMENT", subcategory_code="TRAVEL", amount="100", project_id=self.project.pk)])
        response = submit(self.client,url,body)
        self.assertEqual(response.status_code,204,response.content)
        detail = f"{url}{Reimbursement.objects.get().pk}/"
        def action(code, key, fields=None):
            return FinancialActionTests.do(self, detail, code, key, fields)
        for command in ("submit","dept_approve","lead_approve","finance_approve","general_approve"):
            action(command, "close-" + command)
        self.assertFalse(self.preview()["expense_basis"])
        for amount, reference, on in (("40","CLOSE-BANK-NOV","2026-11-21"),("60","CLOSE-BANK-DEC","2026-12-01")):
            from unittest.mock import patch
            with patch("apps.finance.services.payments.timezone.localdate",return_value=date(2026,12,2)):
                action("pay_line", reference, dict(approved_line_no="1", paid_amount=amount, payment_reference=reference,
                                                   paid_on=on, expense_category_code="TRAVEL"))
        nov = ReimbursementPaymentLine.objects.get(payment_reference="CLOSE-BANK-NOV")
        preview = self.preview()
        self.assertIn("CLOSE-BANK-NOV",preview["expense_basis"])
        self.assertNotIn("CLOSE-BANK-DEC",preview["expense_basis"])
        self.assertIn("终审第 1 轮",preview["expense_basis"])
        self.assertEqual(preview["management_expense_ids"],str(nov.expense_input_id))
        choices = self.client.get(f"{self.url}{self.version.pk}/",{"period_month":"2026-11"}).json()["expense_lines"]
        self.assertEqual([(r["id"],r["fixed_field"]) for r in choices],[(nov.expense_input_id,"management_expense_ids")])
        self.assertIn("终审第 1 轮第 1 行",choices[0]["payment"])
        base = dict(period_month="2026-11-01",source_digest=preview["source_digest"],cost_scope="CHECKED",sales_treatment="INCLUDE")
        self.post({**base,"business_expense_ids":[nov.expense_input_id]},400)
        self.post({**base,"management_expense_ids":[nov.expense_input_id]},204)
        result = MonthResult.objects.get()
        self.assertEqual((result.management_cost,result.profit_amount),(Decimal("40"),Decimal("600")))
        december = self.client.get(self.url,{"period_month":"2026-12"}).json()["results"]
        other = next(row for row in december if row["id"] == self.version.pk)
        self.assertIn("CLOSE-BANK-DEC",other["expense_basis"])
        self.assertNotIn("CLOSE-BANK-NOV",other["expense_basis"])
        self.assertFalse(other["income_basis"])
        trace = self.client.get(f"/api/pm/month-results/{result.pk}/").json()
        adopted_labor = trace["workspace_labor"]
        self.assertEqual(len(adopted_labor), 1)
        self.assertEqual(Decimal(str(adopted_labor[0]["used_amount"])), Decimal("360.00"))
        pending = self.client.get(f"{self.url}{self.version.pk}/", {"period_month": "2026-11"}).json()["pending_labor"]
        self.assertEqual(pending[0]["allocation_batch_id"], adopted_labor[0]["source_version"])
        evidence_path = f"{self.url}{self.version.pk}/labor/{pending[0]['id']}/"
        self.assertEqual(self.client.get(evidence_path, {"period_month":"2026-11"}).status_code, 200)
        self.assertEqual(self.client.get(evidence_path, {"period_month":"2026-12"}).status_code, 403)
        self.assertIn("CLOSE-BANK-NOV", str(trace["sections"]))
        self.assertNotIn("CLOSE-BANK-DEC", str(trace["sections"]))
        evidence = next(s["rows"] for s in trace["sections"] if s["title"] == "本版采用的来源记录")
        source_url = f"/api/pm/month-results/{result.pk}/sources/"
        for kind, title, expected, amount in (("结算确认","所用结算收入","settlement-A","1000"),
                                               ("人工分摊","所用项目人工分摊","360.00","360"),
                                               ("项目费用","所用报销原单","PAY-TO-CLOSE","40")):
            line = next(r for r in evidence if kind in r["source_summary"])
            self.assertEqual(Decimal(str(line["used_amount"])),Decimal(amount))
            detail = self.client.get(f"{source_url}{line['open_source']}/")
            self.assertEqual(detail.status_code,200,detail.content)
            self.assertEqual(detail.json()["source_title"],title)
            self.assertNotIn("actions", detail.json())
            self.assertIn(expected,str(detail.json()))
        self.assertIn("settlement-A", next(r["source_document"] for r in evidence if "结算确认" in r["source_summary"]))
        self.assertNotIn("finance-settlement-A",str(evidence))
        self._expense(amount="10.00")
        listing = self.client.get("/api/pm/month-results/").json()["results"]
        self.assertTrue(next(r for r in listing if r["id"] == result.pk)["requires_source_review"])

        from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
        limited = User.objects.create_user("only-close",PASSWORD,department=self.department,must_change_password=False)
        role = create_role(actor=self.user,catalog=get_catalog(),code="only-close",name="月结来源只读",protected=True)
        fields = tuple(FieldRule("pm.month_result.field."+key,"PLAIN") for key in
                       ("source_document","source_summary","source_version","labor_cost","management_cost"))
        replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,
                               grants=(GrantRule("pm.month_result.action.view","DEPT",fields=fields),))
        assign_role(actor=self.user,catalog=get_catalog(),role_id=role.pk,user_id=limited.pk)
        sign_in(self.client,limited.username)
        limited_detail = self.client.get(f"/api/pm/month-results/{result.pk}/").json()
        adopted = next(s["rows"] for s in limited_detail["sections"] if s["title"] == "本版采用的来源记录")
        self.assertFalse(any("open_source" in r for r in adopted))
        self.assertTrue(all("open_source" not in r and "used_amount" not in r for r in limited_detail.get("workspace_labor", [])))
        self.assertEqual(self.client.get(f"{self.url}{self.version.pk}/",{"period_month":"2026-11"}).status_code,403)
        self.assertNotIn("used_amount", next(r for r in adopted if "人工分摊" in r["source_summary"]))
        for r in evidence:
            if "open_source" in r:
                self.assertEqual(self.client.get(f"{source_url}{r['open_source']}/").status_code,403)
        replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,grants=(
            GrantRule("pm.month_result.action.view","DEPT",fields=fields),
            GrantRule("pm.labor_share.action.view","DEPT",fields=(FieldRule("pm.labor_share.field.allocated_amount","MASKED"),)),
            GrantRule("finance.income.action.view","DEPT",fields=(FieldRule("finance.income.field.settlement_no","PLAIN"),)),
        ))
        limited_detail = self.client.get(f"/api/pm/month-results/{result.pk}/").json()
        adopted = next(s["rows"] for s in limited_detail["sections"] if s["title"] == "本版采用的来源记录")
        allocated = next(r for r in adopted if "人工分摊" in r["source_summary"])
        self.assertEqual(allocated["used_amount"],"***")
        personal = self.client.get(f"{source_url}{allocated['open_source']}/").json()
        self.assertEqual(personal["allocated_amount"],"***")
        self.assertNotIn("employee_name",personal)
        settled = next(r for r in adopted if "结算确认" in r["source_summary"])
        income_detail = self.client.get(f"{source_url}{settled['open_source']}/").json()
        self.assertEqual(income_detail["settlement_no"],"settlement-A")
        self.assertNotIn("recognized_income_amount",income_detail)
        self.assertNotIn("open_source",next(r for r in adopted if "项目费用" in r["source_summary"]))
        for state in ("MASKED","HIDDEN"):
            protected = (FieldRule("pm.month_result.field.source_summary","PLAIN"),
                         FieldRule("pm.month_result.field.management_cost",state))
            replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,
                grants=(GrantRule("pm.month_result.action.view","DEPT",fields=protected),))
            clipped = self.client.get(f"/api/pm/month-results/{result.pk}/").json()
            self.assertNotIn("本版管理费用按科目汇总（元）", [section["title"] for section in clipped["sections"]])

    def test_close_permission_enforces_department_and_evidence_fields(self):
        from apps.org.models import Department
        from apps.pm.close_declaration import CLOSE_REQUIRED
        from apps.pm.models import ProjectVersion
        from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
        self.labor("SCOPED", "360")
        self._settlement(recognized_income_amount="1000")
        verified = self.preview()
        other = Department.objects.create(code="other-close", name="其他经营部门")
        ProjectVersion.objects.filter(pk=self.other_version.pk).update(department=other)
        reader = User.objects.create_user("close-auditor", PASSWORD, department=self.department, must_change_password=False)
        role = create_role(actor=self.user,catalog=get_catalog(),code="limited-close",name="本部月结",protected=True)
        read = (FieldRule("pm.close_review.field.project_name","PLAIN"),FieldRule("pm.close_review.field.income_basis","MASKED"),
                FieldRule("pm.close_review.field.period_month","PLAIN"))
        write = tuple(FieldRule("pm.close_review.field."+key,"HIDDEN",True) for key in CLOSE_REQUIRED)
        replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,grants=(
            GrantRule("pm.close_review.action.view","DEPT",fields=read),GrantRule("pm.close_review.action.close_month","DEPT",fields=write),
        ))
        assign_role(actor=self.user,catalog=get_catalog(),role_id=role.pk,user_id=reader.pk)
        sign_in(self.client,reader.username)
        rows = self.client.get(self.url,{"period_month":"2026-11"}).json()["results"]
        self.assertEqual([r["id"] for r in rows],[self.version.pk])
        self.assertEqual(rows[0]["income_basis"],"***")
        self.assertNotIn("source_digest",rows[0])
        self.assertFalse(rows[0]["actions"])
        for pk, expected in ((self.version.pk,200),(self.other_version.pk,403)):
            response = self.client.get(f"{self.url}{pk}/",{"period_month":"2026-11"})
            self.assertEqual(response.status_code,expected)
            self.assertNotIn("expense_lines",response.json())
            self.assertNotIn("monthly_costs",response.json())
        args = dict(period_month="2026-11-01",source_digest=verified["source_digest"],cost_scope="CHECKED",sales_treatment="EXCLUDE")
        self.post(args,403)
        response = submit(self.client,f"{self.url}{self.other_version.pk}/close_month/",args)
        self.assertEqual(response.status_code,403)
        from apps.pm.close_api import EVIDENCE
        payload = {key:value for key,value in args.items() if key != "cost_scope"}
        url = f"{self.url}{self.version.pk}/"
        self.assertEqual(submit(self.client,url+"preview/",payload).status_code,403)
        grants = (GrantRule("pm.close_review.action.view","DEPT",fields=tuple(
                      FieldRule("pm.close_review.field."+key,"PLAIN") for key in EVIDENCE)),
                  GrantRule("pm.close_review.action.close_month","DEPT",fields=write))
        replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,grants=grants)
        self.assertFalse(self.client.get(url,{"period_month":"2026-11"}).json()["can_preview_amounts"])
        self.assertEqual(submit(self.client,url+"preview/",payload).status_code,403)
        limited_amounts = (FieldRule("pm.month_result.field.profit_amount","PLAIN"),
                          FieldRule("pm.month_result.field.total_cost","MASKED"))
        replace_authorizations(actor=self.user,catalog=get_catalog(),role_id=role.pk,grants=(
            *grants, GrantRule("pm.month_result.action.view","DEPT",fields=limited_amounts)))
        self.assertEqual(submit(self.client,url+"preview/",payload).json(),{"amounts":{"profit_amount":"640.00"}})
        self.assertEqual(submit(self.client,f"{self.url}{self.other_version.pk}/preview/",payload).status_code,403)
        self.assertFalse(MonthResult.objects.exists())

    def test_missing_host_distribution_blocks_even_with_other_confirmed_project_labor(self):
        from apps.hr.tests.processing_fixtures import create_employee, create_projects
        job, _, _ = create_employee("HOST-CHECK",self.department)
        self.project = create_projects(job,self.department,self.department)[0]
        self.version = self.project.versions.get()
        self.command = f"{self.url}{self.version.pk}/close_month/"
        self.labor("OTHER-HOST", "300")
        self._settlement(recognized_income_amount="1000")
        row = self.preview()
        self.assertIn("尚缺有效人工分摊",row["source_issue"])
        self.assertNotIn("close_month",row["actions"])
        self.post(dict(period_month="2026-11-01",source_digest=row["source_digest"],cost_scope="CHECKED",sales_treatment="EXCLUDE"),400)

    def test_management_categories_use_frozen_values_for_all_map_categories_and_legacy_rows(self):
        from apps.pm.close_source_detail import management_summary
        from apps.pm.models import ExpenseInput, MonthResultSource
        lines = [MonthResultSource(component_code="MANAGEMENT_COST",source_kind_code="EXPENSE",used_amount=Decimal("10.00"),
                      basis_snapshot={"expense_category_code": category.value}) for category in ExpenseInput.Category]
        lines += [MonthResultSource(component_code="MANAGEMENT_COST",source_kind_code="SHARED_EXPENSE",
                      used_amount=Decimal("-1.25"),basis_snapshot={"expense_category_code":"RENT"}),
                  MonthResultSource(component_code="MANAGEMENT_COST",source_kind_code="EXPENSE",
                      used_amount=Decimal("0.01"),basis_snapshot={})]
        rows = {r["cost_category"]:r for r in management_summary(lines)}
        self.assertEqual(set(rows), {c.label for c in ExpenseInput.Category} | {"历史未标科目"})
        self.assertEqual(rows["租金"], {"cost_category":"租金","direct_amount":"10.00",
                                       "shared_amount":"-1.25","category_total":"8.75"})
        self.assertEqual(rows["历史未标科目"]["direct_amount"], "0.01")
        lines[0].used_amount = None
        self.assertEqual(management_summary(lines), [])

    def test_missing_facts_explain_block_and_declared_view_scope(self):
        preview = self.preview()
        self.assertIn("缺少本月已确认的最终结款金额",preview["source_issue"])
        self.assertIn("人工分摊",preview["source_issue"])
        self.assertNotIn("close_month",preview["actions"])
        self.post(dict(period_month="2026-11-01",source_digest=preview["source_digest"],cost_scope="CHECKED",
                       sales_treatment="EXCLUDE"),400)
        user = User.objects.create_user("no-close",PASSWORD,must_change_password=False)
        sign_in(self.client,user.username)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertFalse(MonthResult.objects.exists())
