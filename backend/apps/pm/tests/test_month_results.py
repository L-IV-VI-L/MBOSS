"""项目月度结果的确认范围、来源防重及版本回归。"""

import base64
from datetime import date, datetime
from decimal import Decimal
from json import loads
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost, EmployeeMonthCostLine
from apps.hr.models import Employee, Employment
from apps.hr.payroll_models import PayrollBatch, PayrollRecord
from apps.hr.services.payroll_inputs import confirm_social_input, record_social_input
from apps.hr.services.payroll_crypto import seal_payroll_payload
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult, MonthResultSource
from apps.pm.services.allocations import (
    confirm_labor_allocation_batch, get_confirmed_project_allocations, record_labor_allocation_batch,
)
from apps.pm.services.finance_inputs import (
    confirm_expense_input, confirm_monthly_finance_input, confirm_settlement_feedback,
    record_expense_input, record_monthly_finance_input, record_settlement_feedback,
)
from apps.pm.services.month_results import (
    _summarize, confirm_month_result, get_confirmed_month_result, month_result_review_payload,
    month_result_source_reviews, record_month_result,
)
from apps.pm.tests.month_results_preview_urls import month_results
from apps.pm.tests.project_overview_preview_urls import overview


class MonthResultTests(TestCase):
    """使用确认财务来源复核月度版本。"""

    month = date(2026, 11, 1)
    next_month = date(2026, 12, 1)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="month-result", name="样例运营部")
        cls.client_record = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="样例客户",
            create_request_key="fixture-customer", create_request_fingerprint="a" * 64,
        )
        cls.project, cls.version = cls._project(1)
        cls.other, cls.other_version = cls._project(2)

    @classmethod
    def _project(cls, number):
        project = Project.objects.create(
            client=cls.client_record, project_code=f"P202611{number:04d}", code_month=cls.month, sequence_no=number,
            create_request_key=f"fixture-project-{number}", create_request_fingerprint="b" * 64,
            name=f"样例品牌项目 {number}", department=cls.department, starts_on=cls.month,
        )
        version = ProjectVersion.objects.create(
            project=project, revision_no=1, effective_from_at=datetime(2026, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai")),
            department=cls.department, department_name_snapshot=cls.department.name, project_name_snapshot=project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        return project, version

    def _result(self, **overrides):
        return record_month_result(**{
            "project_id": self.project.id, "project_version_id": self.version.id, "period_month": self.month, **overrides,
        })

    def _settlement(self, *, confirm=True, **overrides):
        source = record_settlement_feedback(**{
            "project_id": self.project.id, "feedback_key": "confirmed-income",
            "business_period_month": self.month, "settlement_period_month": self.next_month,
            "feedback_kind_code": "SETTLEMENT", "financial_record_key": "settlement-A",
            "occurred_at": datetime(2026, 11, 30, 23, 59, tzinfo=ZoneInfo("Asia/Shanghai")),
            "source_record_key": "finance-settlement-A", "source_version_key": "1", "source_system_code": "FINANCE",
            "recognized_income_amount": "0.00",
            "settlement_amount": overrides.get("recognized_income_amount", "0.00"), **overrides,
        })
        return confirm_settlement_feedback(source.pk) if confirm else source

    def test_cross_month_uses_final_settlement_at_beijing_midnight(self):
        """十一月的业务于十二月一日零点结款十万，仅十二月能采用，原业务依据仍可查。"""
        income = self._settlement(occurred_at=datetime(2026, 12, 1, tzinfo=ZoneInfo("Asia/Shanghai")),
                                  recognized_income_amount="99800", settlement_amount="100000")
        with self.assertRaises(ValidationError):
            self._result(settlement_feedback_ids=[income.pk])
        december = self._result(period_month=self.next_month, settlement_feedback_ids=[income.pk])
        self.assertEqual(december.selected_income_amount, Decimal("100000.00"))
        self.assertEqual(december.sources.get().basis_snapshot["business_period_month"], "2026-11-01")

    def test_legacy_snapshot_reports_mismatch_without_rewriting_income(self):
        source = self._settlement(settlement_amount="900.00", recognized_income_amount="1100.00")
        snapshot = self._result(settlement_feedback_ids=[source.pk])
        MonthResult.objects.filter(pk=snapshot.pk).update(calculation_version="PM_MONTH_RESULT_V1", selected_income_amount="1100")
        snapshot.sources.update(used_amount="1100")
        self.assertIn("ACTUAL_SETTLEMENT_CHANGED", [r["code"] for r in month_result_source_reviews([snapshot.pk])[snapshot.pk]])
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.selected_income_amount, Decimal("1100.00"))

    def test_registering_cost_retains_original_sales_voucher_and_prevents_using_it_twice(self):
        from apps.pm.services.business_costs import register_cost
        sales = confirm_monthly_finance_input(record_monthly_finance_input(project_id=self.project.pk,
            period_month=self.month, sales_expense="80", source_system_code="FINANCE", source_record_key="cash-17",
            source_line_key="7", source_version_key="1").pk)
        updated = register_cost(self.project, self.month, sales.revision_no, "3000", "0", "本月品牌固定采购额", None)
        duplicate = self._expense(source_system_code="FINANCE", source_record_key="cash-17", source_line_key="7", amount="80")
        with self.assertRaisesMessage(ValidationError, "同一原始费用行"):
            self._result(finance_input_id=updated.pk, expense_sources=[{"expense_input_id":duplicate.pk, "component_code":"SALES_COST"}])
        snapshot = self._result(finance_input_id=updated.pk)
        line = snapshot.sources.get(component_code="SALES_COST")
        self.assertEqual((line.used_amount, line.basis_snapshot["original_input_id"], line.basis_snapshot["source_record_key"]),
                         (Decimal("80.00"), sales.pk, "cash-17"))

    def _expense(self, **overrides):
        return confirm_expense_input(record_expense_input(**{
            "expense_key": "expense-A", "project_id": self.project.id, "period_month": self.month,
            "expense_category_code": "RENT", "assignment_code": "DIRECT", "amount": "31.00",
            "source_record_key": "finance-expense-A", "source_version_key": "1", "source_system_code": "FINANCE",
            **overrides,
        }).id)

    def _employee_cost(self, employee, amount, *, previous=None, confirm=True):
        revision = previous.revision_no + 1 if previous else 1
        cipher, version = seal_payroll_payload(
            {"cost_amount": amount}, purpose="employee-month-cost",
            identity=[employee.id, self.month.isoformat(), revision],
        )
        return EmployeeMonthCost.objects.create(
            employee=employee, department=self.department, period_month=self.month, revision_no=revision, supersedes=previous,
            cost_basis_code="GROSS_PLUS_EMPLOYER_SOCIAL", input_manifest_digest="a" * 64,
            amount_ciphertext=cipher, key_version=version, status_code=ConfirmationStatus.CONFIRMED if confirm else ConfirmationStatus.DRAFT,
            confirmed_at=timezone.now() if confirm else None,
        )

    def _month_context(self, project):
        request = RequestFactory().get("/api/preview/month-results/", {"project_id": project.pk, "period_month": self.month})
        return loads(month_results.__wrapped__(request).content)

    def _overview(self, project):
        request = RequestFactory().get("/api/preview/project-overview/", {"period_month": self.month})
        return next(row for row in loads(overview.__wrapped__(request).content)["items"] if row["id"] == project.pk)

    def test_explicit_zero_and_missing_costs_are_distinct_with_frozen_sources(self):
        income = self._settlement()
        expense = self._expense()
        finance = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.project.id, period_month=self.month, source_record_key="business-month-input",
            source_version_key="1", base_cost="55.00", sales_expense="0.00",
        ).id)
        values = {
            "settlement_feedback_ids": [income.id], "finance_input_id": finance.id,
            "expense_sources": [{"expense_input_id": expense.id, "component_code": "MANAGEMENT_COST"}],
            "complete_cost_components": ["MANAGEMENT_COST", "BUSINESS_COST", "SALES_COST"], "include_sales_expense": False,
        }
        result = self._result(**values)
        self.assertEqual(self._result(**values).id, result.id)
        self.assertEqual(result.recognized_income_amount, Decimal("0.00"))
        self.assertEqual(result.business_cost, Decimal("55.00"))
        self.assertEqual(result.management_cost, Decimal("31.00"))
        self.assertEqual(result.sales_expense, Decimal("0.00"))
        self.assertIsNone(result.labor_cost)
        self.assertIsNone(result.profit_amount)
        self.assertIsNone(result.settlement_estimate)
        self.assertEqual(result.status_code, ConfirmationStatus.INCOMPLETE)
        self.assertIn("人工分摊", result.incomplete_reason)
        self.assertEqual(result.sources.count(), 4)
        self.assertEqual(result.sources.get(settlement_feedback=income).basis_snapshot["settlement_period_month"], "2026-12-01")
        with self.assertRaises(ValidationError):
            confirm_month_result(result.id)
        self.assertIsNone(get_confirmed_month_result(project_id=self.project.id, period_month=self.month))

    def test_rejects_wrong_scope_duplicate_accounting_and_non_income_receipts(self):
        income = self._settlement()
        duplicate = self._settlement(feedback_key="duplicate-input", source_record_key="duplicated-settlement")
        receipt = self._settlement(
            feedback_key="actual-payment", feedback_kind_code="COLLECTION", financial_record_key="receipt-1",
            source_record_key="actual-payment", recognized_income_amount=None, collection_amount="301.00",
        )
        other_expense = self._expense(project_id=self.other.id)
        shared = self._expense(
            expense_key="shared-A", project_id=None, assignment_code="SHARED", source_record_key="shared-expense",
        )
        for arguments in (
            {"project_version_id": self.other_version.id},
            {"settlement_feedback_ids": [receipt.id]},
            {"settlement_feedback_ids": [income.id, duplicate.id]},
            {"settlement_feedback_ids": [income.id, income.id]},
            {"expense_sources": [{"expense_input_id": other_expense.id, "component_code": "MANAGEMENT_COST"}]},
            {"expense_sources": [{"expense_input_id": shared.id, "component_code": "MANAGEMENT_COST"}]},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValidationError):
                self._result(**arguments)
        self.assertFalse(MonthResult.objects.exists())

    def test_upstream_confirmed_correction_creates_result_revision_without_rewriting_history(self):
        income = self._settlement(recognized_income_amount="-200.00")
        original = self._result(settlement_feedback_ids=[income.id])
        corrected = self._settlement(
            source_version_key="2", supersedes_id=income.id, correction_reason="核对结算后的退款差额",
            recognized_income_amount="-20.00",
        )
        with self.assertRaises(ValidationError):
            self._result(settlement_feedback_ids=[income.id], supersedes_id=original.id, correction_reason="沿用旧来源")
        replacement = self._result(
            settlement_feedback_ids=[corrected.id], supersedes_id=original.id, correction_reason="采用新结算版本",
        )
        self.assertEqual(replacement.revision_no, 2)
        self.assertEqual(replacement.selected_income_amount, Decimal("-20.00"))
        original.refresh_from_db()
        self.assertEqual(original.recognized_income_amount, Decimal("-200.00"))
        self.assertEqual(original.sources.get().settlement_feedback_id, income.id)

    def test_sums_known_values_only_with_explicit_sales_treatment(self):
        facts = [
            {"component_code": code, "used_amount": Decimal(value)} for code, value in (
                ("RECOGNIZED_INCOME", "-5.00"), ("BUSINESS_COST", "10.00"), ("LABOR_COST", "30.00"), ("SALES_COST", "5.00"),
            )
        ]
        options = {"complete_cost_components": ["BUSINESS_COST", "MANAGEMENT_COST", "SALES_COST"], "include_sales_expense": None}
        self.assertIsNone(_summarize(facts, options)["total_cost"])
        excluded = _summarize(facts, {**options, "include_sales_expense": False})
        included = _summarize(facts, {**options, "include_sales_expense": True})
        self.assertEqual(excluded["management_cost"], Decimal("0.00"))
        self.assertEqual(excluded["profit_amount"], Decimal("-45.00"))
        self.assertEqual(included["profit_amount"], Decimal("-50.00"))

    def test_result_source_constraint_rejects_wrong_reference_kind(self):
        result = self._result()
        with self.assertRaises(IntegrityError), transaction.atomic():
            MonthResultSource.objects.create(
                result=result, line_no=1, source_kind_code="SETTLEMENT", component_code="RECOGNIZED_INCOME",
                consumption_key="missing-fact", basis_snapshot={},
            )

    @override_settings(
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1",
        MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode("ascii")},
    )
    def test_complete_result_freezes_current_labor_and_confirmed_corrections(self):
        employee = Employee.objects.create(full_name="分摊样例员工")
        cost = self._employee_cost(employee, "300.00")
        allocation = confirm_labor_allocation_batch(record_labor_allocation_batch(
            batch_code="known-allocation", period_month=self.month, rule_version="REVIEWED",
            coverage_code="COMPANY", sources=[{
                "employee_month_cost_id": cost.id, "personnel_group_code": "HOST", "basis_note": "样例明确成本分摊",
                "destinations": [{"project_id": self.project.id, "allocated_amount": "30.00"}],
            }],
        ).id)
        income = self._settlement(recognized_income_amount="-5.00")
        expense = self._expense(amount="10.00")
        common = {
            "allocation_batch_id": allocation.id, "complete_cost_components": ["BUSINESS_COST", "MANAGEMENT_COST"],
            "include_sales_expense": False,
        }
        original = confirm_month_result(self._result(
            **common, settlement_feedback_ids=[income.id],
            expense_sources=[{"expense_input_id": expense.id, "component_code": "BUSINESS_COST"}],
        ).id)
        self.assertEqual(original.profit_amount, Decimal("-45.00"))
        self.assertEqual(original.total_cost, Decimal("40.00"))
        labor = original.sources.get(source_kind_code=MonthResultSource.Kind.LABOR)
        self.assertEqual(labor.labor_allocation.allocated_amount, Decimal("30.00"))
        self.assertIsNone(labor.used_amount)
        self.assertIsNone(next(row for row in original.calculation_snapshot["sources"] if row["source_kind_code"] == "LABOR")["used_amount"])

        correction = self._settlement(
            recognized_income_amount="200.00", source_version_key="2", supersedes_id=income.id, correction_reason="重新对账",
            confirm=False,
        )
        self.assertEqual(month_result_source_reviews([original.pk]), {})
        self.assertEqual(self._overview(self.project)["profit"], "-45.00")
        confirm_settlement_feedback(correction.pk)
        flagged = self._overview(self.project)
        self.assertIsNone(flagged["income"])
        self.assertEqual(flagged["total_cost"], "40.00")
        self.assertIsNone(flagged["profit"])
        self.assertEqual([item["code"] for item in flagged["source_review_reasons"]], ["SETTLEMENT_REVISED"])
        pending = self._result(
            **common, settlement_feedback_ids=[correction.id], supersedes_id=original.id, correction_reason="新结算单",
            expense_sources=[{"expense_input_id": expense.id, "component_code": "BUSINESS_COST"}],
        )
        scope = {"project_id": self.project.id, "period_month": self.month}
        self.assertEqual(get_confirmed_month_result(**scope).id, original.id)
        context = self._month_context(self.project)
        self.assertEqual([row["id"] for row in context["settlements"]], [correction.pk])
        self.assertFalse(context["results"][0]["is_current_confirmed"])
        self.assertTrue(context["results"][1]["is_current_confirmed"])
        self.assertEqual(context["results"][1]["profit_amount"], "-45.00")
        fixed_expense = self._expense(
            amount="20.00", source_version_key="2", supersedes_id=expense.id, correction_reason="补记房租",
        )
        with self.assertRaises(ValidationError):
            confirm_month_result(pending.id)
        updated = confirm_month_result(self._result(
            **common, settlement_feedback_ids=[correction.id], supersedes_id=pending.id, correction_reason="采用新版房租",
            expense_sources=[{"expense_input_id": fixed_expense.id, "component_code": "BUSINESS_COST"}],
        ).id)
        self.assertEqual(updated.profit_amount, Decimal("150.00"))
        self.assertEqual(get_confirmed_month_result(**scope).id, updated.id)
        self.assertFalse(self._overview(self.project)["requires_source_review"])
        original.refresh_from_db()
        self.assertEqual(original.profit_amount, Decimal("-45.00"))

    def test_only_used_monthly_finance_lines_mark_their_components(self):
        finance = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.project.pk, period_month=self.month, source_record_key="sales-only", source_version_key="1",
            sales_expense="12.00",
        ).pk)
        result = self._result(finance_input_id=finance.pk, complete_cost_components=["SALES_COST"], include_sales_expense=False)
        unused = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.other.pk, period_month=self.month, source_record_key="dates-only", source_version_key="1",
            expected_collection_on=self.next_month,
        ).pk)
        no_adoption = self._result(project_id=self.other.pk, project_version_id=self.other_version.pk, finance_input_id=unused.pk)
        self.assertEqual(no_adoption.sources.count(), 0)
        for source in (finance, unused):
            revised = record_monthly_finance_input(
                project_id=source.project_id, period_month=self.month, source_record_key=source.source_record_key,
                source_version_key="2", supersedes_id=source.pk, correction_reason="财务确认更正", sales_expense="21.00",
            )
            confirm_monthly_finance_input(revised.pk)
        reviews = month_result_source_reviews([result.pk, no_adoption.pk])
        self.assertEqual(set(reviews), {result.pk})
        self.assertEqual([row["code"] for row in reviews[result.pk]], ["MONTHLY_FINANCE_REVISED"])
        self.assertEqual(month_result_review_payload(result, reviews[result.pk])["source_review_fields"], ["sales_expense"])
        self.assertEqual(result.sales_expense, Decimal("12.00"))

    def test_rejects_one_origin_from_monthly_input_and_expense_under_different_components(self):
        fields = {"source_system_code": "FINANCE", "source_record_key": "shared-origin", "source_line_key": "line-10"}
        finance = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.project.pk, period_month=self.month, source_version_key="1", base_cost="31", **fields,
        ).pk)
        expense = self._expense(source_version_key="2", **fields)
        with self.assertRaisesMessage(ValidationError, "多个入口或科目"):
            self._result(
                finance_input_id=finance.pk,
                expense_sources=[{"expense_input_id": expense.pk, "component_code": "MANAGEMENT_COST"}],
            )

    def _cost_share(self, cost, project=None, code="upstream-cost-check"):
        project = self.project if project is None else project
        return record_labor_allocation_batch(
            batch_code=code, period_month=self.month, rule_version="REVIEWED", coverage_code="COMPANY",
            sources=[{
                "employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "明确人工去向",
                "destinations": [{"project_id": project.pk, "allocated_amount": "30.00"}],
            }],
        )

    def _using_labor(self, allocation, **overrides):
        return self._result(**{
            "allocation_batch_id": allocation.pk, "settlement_feedback_ids": [self._settlement().pk],
            "complete_cost_components": ["BUSINESS_COST", "MANAGEMENT_COST"], "include_sales_expense": False, **overrides,
        })

    @override_settings(
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1",
        MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode("ascii")},
    )
    def test_original_expense_across_projects_and_unmapped_aggregate_cannot_confirm(self):
        origin = {"source_system_code": "FINANCE", "source_record_key": "aggregate-origin"}
        finance = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=self.project.pk, period_month=self.month, source_version_key="1", base_cost="32", **origin,
        ).pk)
        first_cost = self._employee_cost(Employee.objects.create(full_name="甲人工"), "100.00")
        second_cost = self._employee_cost(Employee.objects.create(full_name="乙人工"), "100.00")
        first = confirm_labor_allocation_batch(self._cost_share(first_cost).pk)
        second = confirm_labor_allocation_batch(self._cost_share(second_cost, self.other, "other-labor").pk)
        unrelated = self._expense()
        mixed = self._using_labor(
            first, finance_input_id=finance.pk,
            expense_sources=[{"expense_input_id": unrelated.pk, "component_code": "MANAGEMENT_COST"}],
        )
        with self.assertRaisesMessage(ValidationError, "未逐行匹配原单"):
            confirm_month_result(mixed.pk)
        original = confirm_month_result(self._using_labor(
            first, finance_input_id=finance.pk, supersedes_id=mixed.pk, correction_reason="仅采用合计",
        ).pk)
        self.assertEqual(original.business_cost, Decimal("32"))

        same_origin = self._expense(expense_key="same-origin-other-brand", project_id=self.other.pk, source_version_key="2", **origin)
        income = self._settlement(
            project_id=self.other.pk, feedback_key="other-income", financial_record_key="other-document",
            source_record_key="other-income-source",
        )
        with self.assertRaisesMessage(ValidationError, "已有其他当前月结采用"):
            confirm_month_result(self._using_labor(
                second, project_id=self.other.pk, project_version_id=self.other_version.pk, settlement_feedback_ids=[income.pk],
                expense_sources=[{"expense_input_id": same_origin.pk, "component_code": "MANAGEMENT_COST"}],
            ).pk)

    def _upstream_cost_version_case(self, *, upstream):
        employee = Employee.objects.create(full_name="成本来源样例")
        employment = Employment.objects.create(employee=employee, episode_no=1, employee_no="COST-TEST-01", hired_on=self.month)
        cost = self._employee_cost(employee, "100.00")
        if upstream == "social":
            base = {
                "employee_id": employee.pk, "period_month": self.month, "source_system_code": "FINANCE",
                "source_record_key": "cost-social",
            }
            current = confirm_social_input(record_social_input(**base, source_version_key="1", employer_amount="100").pk)
            corrected = record_social_input(
                **base, source_version_key="2", employer_amount="150", supersedes_id=current.pk, change_reason="社保补录",
            )
            source = {"social_input": current, "cost_component_code": "EMPLOYER_SOCIAL"}
            confirm = lambda: confirm_social_input(corrected.pk)
        else:
            base_batch = {
                "batch_code": "upstream-wage", "batch_kind_code": PayrollBatch.Kind.REGULAR, "period_month": self.month,
                "business_period_start": self.month, "business_period_end": self.next_month, "calculation_version": "TEST",
            }
            old_batch = PayrollBatch.objects.create(**base_batch)
            new_batch = PayrollBatch.objects.create(**base_batch, revision_no=2, supersedes=old_batch)
            base_pay = {
                "employee": employee, "employment": employment, "employee_no_snapshot": employment.employee_no,
                "employee_name_snapshot": employee.full_name, "gross_fingerprint": "a" * 64, "amount_ciphertext": b"wage-test",
            }
            current = PayrollRecord.objects.create(**base_pay, batch=old_batch, gross_confirmed_at=timezone.now())
            corrected = PayrollRecord.objects.create(**base_pay, batch=new_batch)
            source = {"payroll_record": current, "cost_component_code": "GROSS_WAGE"}

            def confirm():
                PayrollRecord.objects.filter(pk=corrected.pk).update(gross_confirmed_at=timezone.now())

        cipher, key = seal_payroll_payload(
            {"cost_amount": "100.00"}, purpose="employee-month-cost-line",
            identity=[employee.pk, self.month.isoformat(), 1, "upstream-test"],
        )
        EmployeeMonthCostLine.objects.create(
            employee_month_cost=cost, employment=employment, line_no=1, business_period_month=self.month,
            consumption_key="upstream-test", amount_ciphertext=cipher, key_version=key, **source,
        )
        allocation = confirm_labor_allocation_batch(self._cost_share(cost).pk)
        original = confirm_month_result(self._using_labor(allocation).pk)
        self.assertFalse(month_result_source_reviews([original.pk]))

        confirm()
        self.assertEqual([item["code"] for item in month_result_source_reviews([original.pk])[original.pk]], ["LABOR_COST_REVISED"])
        with self.assertRaisesMessage(ValidationError, "工资、社保来源已更正"):
            self._cost_share(cost, code="after-upstream")
        with self.assertRaisesMessage(ValidationError, "工资、社保来源已更正"):
            self._using_labor(allocation, supersedes_id=original.pk, correction_reason="旧分摊重算")
        original.refresh_from_db()
        self.assertEqual(original.labor_cost, Decimal("30.00"))

    @override_settings(
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1",
        MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode("ascii")},
    )
    def test_confirmed_social_revision_invalidates_adopted_labor_cost(self):
        self._upstream_cost_version_case(upstream="social")

    @override_settings(
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1",
        MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode("ascii")},
    )
    def test_frozen_gross_revision_invalidates_cost_but_draft_successor_does_not(self):
        self._upstream_cost_version_case(upstream="wage")

    @override_settings(
        MBOSS_PAYROLL_ACTIVE_KEY="test-v1",
        MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode("ascii")},
    )
    def test_labor_cost_review_only_affects_brand_adopting_that_employees_share(self):
        employee = Employee.objects.create(full_name="品牌甲员工")
        cost_a = self._employee_cost(employee, "300.00")
        cost_b = self._employee_cost(Employee.objects.create(full_name="品牌乙员工"), "400.00")

        def allocation(cost, project, share):
            return {"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "明确品牌分摊",
                    "destinations": [{"project_id": project.pk, "allocated_amount": share}]}

        batch_args = {"batch_code": "both-brands", "period_month": self.month, "rule_version": "REVIEWED", "coverage_code": "COMPANY"}
        source_b = allocation(cost_b, self.other, "40.00")
        batch = confirm_labor_allocation_batch(record_labor_allocation_batch(
            **batch_args, sources=[allocation(cost_a, self.project, "30.00"), source_b],
        ).pk)
        income_a = self._settlement(recognized_income_amount="300.00")
        income_b = self._settlement(
            project_id=self.other.pk, feedback_key="confirmed-income-b", source_record_key="finance-settlement-b",
            financial_record_key="settlement-B", recognized_income_amount="400.00",
        )
        common = {"complete_cost_components": ["BUSINESS_COST", "MANAGEMENT_COST"], "include_sales_expense": False}
        original_a = confirm_month_result(self._result(**common, allocation_batch_id=batch.pk, settlement_feedback_ids=[income_a.pk]).pk)
        original_b = confirm_month_result(self._result(
            **common, project_id=self.other.pk, project_version_id=self.other_version.pk,
            allocation_batch_id=batch.pk, settlement_feedback_ids=[income_b.pk],
        ).pk)
        original_ids = [original_a.pk, original_b.pk]
        updated_cost = self._employee_cost(employee, "310.00", previous=cost_a, confirm=False)
        self.assertEqual(month_result_source_reviews(original_ids), {})
        updated_cost.status_code = ConfirmationStatus.CONFIRMED
        updated_cost.confirmed_at = timezone.now()
        updated_cost.save(update_fields=["status_code", "confirmed_at"])
        reviews = month_result_source_reviews(original_ids)
        self.assertEqual(set(reviews), {original_a.pk})
        self.assertEqual([row["code"] for row in reviews[original_a.pk]], ["LABOR_COST_REVISED"])
        self.assertEqual(self._overview(self.project)["income"], "300.00")
        self.assertIsNone(self._overview(self.project)["profit"])
        self.assertEqual(self._overview(self.other)["profit"], "360.00")
        self.assertEqual(self._month_context(self.project)["allocations"], [])
        self.assertEqual([row["id"] for row in self._month_context(self.other)["allocations"]], [batch.pk])
        with self.assertRaisesMessage(ValidationError, "人员成本已有更新确认版本"):
            get_confirmed_project_allocations(batch_id=batch.pk, project_id=self.project.pk, period_month=self.month)
        usable, = get_confirmed_project_allocations(batch_id=batch.pk, project_id=self.other.pk, period_month=self.month)
        self.assertEqual(usable.allocated_amount, Decimal("40.00"))

        next_batch = record_labor_allocation_batch(
            **batch_args, supersedes_id=batch.pk, change_reason="品牌甲人工成本更新",
            sources=[allocation(updated_cost, self.project, "31.00"), source_b],
        )
        self.assertNotIn(original_b.pk, month_result_source_reviews(original_ids))
        confirm_labor_allocation_batch(next_batch.pk)
        self.assertEqual([row["code"] for row in month_result_source_reviews(original_ids)[original_b.pk]], ["LABOR_ALLOCATION_REVISED"])
        repaired = confirm_month_result(self._result(
            **common, allocation_batch_id=next_batch.pk, settlement_feedback_ids=[income_a.pk],
            supersedes_id=original_a.pk, correction_reason="采用当前人工分摊",
        ).pk)
        self.assertEqual(repaired.profit_amount, Decimal("269.00"))
        self.assertFalse(self._overview(self.project)["requires_source_review"])
        original_a.refresh_from_db()
        self.assertEqual(original_a.profit_amount, Decimal("270.00"))
