"""用已确认财务来源验证整笔共享分摊和跨品牌月结守恒。"""

import base64
import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.hr.services.payroll_crypto import seal_payroll_payload
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, ExpenseAllocation, Project, ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.services.expense_allocation import (
    ExpenseBalanceConflict, confirm_expense_allocation, expense_review_reasons, get_confirmed_project_expense_shares,
    record_expense_allocation,
)
from apps.pm.services.finance_inputs import confirm_expense_input, confirm_settlement_feedback, record_expense_input, record_settlement_feedback
from apps.pm.services.month_results import confirm_month_result, get_confirmed_month_result, record_month_result
from apps.pm.tests.expense_allocation_preview_urls import confirm as confirm_allocation_view
from apps.pm.tests.expense_allocation_preview_urls import shared_expenses
from apps.pm.tests.month_results_preview_urls import confirm as confirm_result_view
from apps.pm.tests.month_results_preview_urls import month_results
from apps.pm.tests.project_overview_preview_urls import overview


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": base64.b64encode(b"k" * 32).decode()})
class ExpenseAllocationTests(TestCase):
    """两品牌、同一共享来源及完整项目月结链路。"""

    month = date(2026, 11, 1)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="shared-expense", name="运营部")
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="样例客户",
            create_request_key="expense-customer", create_request_fingerprint="a" * 64,
        )
        cls.projects, cls.versions = [], []
        for number in (1, 2):
            project = Project.objects.create(
                client=client, project_code=f"P202611{number:04d}", code_month=cls.month, sequence_no=number,
                create_request_key=f"expense-project-{number}", create_request_fingerprint="b" * 64,
                name=f"品牌{number}", department=cls.department, starts_on=cls.month,
            )
            version = ProjectVersion.objects.create(
                project=project, revision_no=1, effective_from_at=datetime(2026, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai")),
                department=cls.department, department_name_snapshot=cls.department.name, project_name_snapshot=project.name,
                project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
            )
            cls.projects.append(project)
            cls.versions.append(version)

    def expense(self, **changes):
        data = {"expense_key": "共享租金", "period_month": self.month, "expense_category_code": "RENT", "amount": "1000.00",
                "assignment_code": "SHARED", "source_system_code": "FINANCE", "source_record_key": "单据-FIN-租金",
                "source_version_key": "1", **changes}
        return confirm_expense_input(record_expense_input(**data).pk)

    def plan(self, expense, key="split-1", shares=None, **changes):
        data = {
            "expense_input_id": expense.pk, "request_key": key, "basis": "经办人核对的品牌份额及合同明细",
            "shares": [{"project_id": project.pk, "amount": amount} for project, amount in zip(self.projects, ["600.00", "400.00"])]
            if shares is None else shares, **changes,
        }
        return record_expense_allocation(**data)

    def settle(self, project):
        return confirm_settlement_feedback(record_settlement_feedback(
            project_id=project.pk, feedback_key=f"income-{project.pk}", business_period_month=self.month,
            settlement_period_month=self.month, feedback_kind_code="SETTLEMENT", financial_record_key=f"sheet-{project.pk}",
            source_record_key=f"finance-{project.pk}", source_version_key="1", recognized_income_amount="2000.00",
            settlement_amount="2000.00",
            occurred_at=datetime(2026, 11, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
        ).pk)

    def labor(self):
        employee = Employee.objects.create(full_name="样例人工")
        encrypted, key = seal_payroll_payload(
            {"cost_amount": "20.00"}, purpose="employee-month-cost", identity=[employee.id, self.month.isoformat(), 1],
        )
        cost = EmployeeMonthCost.objects.create(
            employee=employee, department=self.department, period_month=self.month,
            cost_basis_code="GROSS_PLUS_EMPLOYER_SOCIAL", input_manifest_digest="c" * 64,
            amount_ciphertext=encrypted, key_version=key, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        batch = record_labor_allocation_batch(
            batch_code="shared-expense-fixture", period_month=self.month, rule_version="EXPLICIT",
            coverage_code="COMPANY", sources=[{"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST", "basis_note": "人工分摊已核对",
                "destinations": [{"project_id": project.pk, "allocated_amount": "10.00"} for project in self.projects]}],
        )
        return confirm_labor_allocation_batch(batch.pk)

    def month_result(self, index, settlement, labor, plan, **changes):
        data = {
            "project_id": self.projects[index].pk, "project_version_id": self.versions[index].pk, "period_month": self.month,
            "settlement_feedback_ids": [settlement.pk], "allocation_batch_id": labor.pk,
            "complete_cost_components": ["BUSINESS_COST", "MANAGEMENT_COST"], "include_sales_expense": False,
            "shared_expense_sources": [{"expense_allocation_id": plan.pk, "component_code": "MANAGEMENT_COST"}], **changes,
        }
        return record_month_result(**data)

    def test_reallocation_blocks_double_consumption_until_other_brand_recloses(self):
        expense, labor = self.expense(), self.labor()
        settlements = [self.settle(project) for project in self.projects]
        original_plan = confirm_expense_allocation(self.plan(expense).pk)
        originals = [confirm_month_result(self.month_result(index, settlement, labor, original_plan).pk)
                     for index, settlement in enumerate(settlements)]
        self.assertEqual([row.management_cost for row in originals], [Decimal(600), Decimal(400)])
        revised = self.plan(expense, "split-2", [
            {"project_id": self.projects[0].pk, "amount": "400"}, {"project_id": self.projects[1].pk, "amount": "500"},
        ], supersedes_id=original_plan.pk, correction_reason="按合同重新核对品牌份额")
        self.assertEqual(expense_review_reasons([row.pk for row in originals]), {})
        self.assertIn(original_plan.pk, get_confirmed_project_expense_shares(project_id=self.projects[1].pk, period_month=self.month))
        confirm_expense_allocation(revised.pk)
        self.assertEqual(revised.unallocated_amount, Decimal("100"))
        self.assertEqual(set(expense_review_reasons([row.pk for row in originals])), {row.pk for row in originals})

        factory = RequestFactory()
        dashboard = json.loads(overview.__wrapped__(factory.get("/preview", {"period_month": self.month.isoformat()})).content)
        self.assertTrue(all(row["requires_expense_review"] and row["profit"] is None for row in dashboard["items"]))

        blocked = self.month_result(1, settlements[1], labor, revised, supersedes_id=originals[1].pk, correction_reason="采用新分摊")
        with self.assertRaises(ExpenseBalanceConflict):
            confirm_month_result(blocked.pk)
        response = confirm_result_view.__wrapped__(factory.post(
            "/preview", {"project_id": self.projects[1].pk}, content_type="application/json",
        ), blocked.pk)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(get_confirmed_month_result(project_id=self.projects[1].pk, period_month=self.month).pk, originals[1].pk)
        updated_first = confirm_month_result(self.month_result(
            0, settlements[0], labor, revised, supersedes_id=originals[0].pk, correction_reason="采用新分摊",
        ).pk)
        updated_second = confirm_month_result(blocked.pk)
        self.assertEqual(updated_first.management_cost + updated_second.management_cost + revised.unallocated_amount, expense.amount)
        self.assertEqual(expense_review_reasons([updated_first.pk, updated_second.pk]), {})
        originals[0].refresh_from_db()
        self.assertEqual(originals[0].management_cost, Decimal(600))
        old_line = originals[0].sources.get(expense_allocation=original_plan)
        self.assertEqual((old_line.expense_input_id, old_line.used_amount), (expense.pk, Decimal(600)))

    def test_rejects_invalid_shares_and_duplicate_origin_retains_signed_unallocated(self):
        expense = self.expense(amount="-100.00")
        for value in ("100", "-100.01", "-40.001", "0"):
            with self.assertRaises(ValidationError):
                self.plan(expense, shares=[{"project_id": self.projects[0].pk, "amount": value}])
        unallocated = confirm_expense_allocation(self.plan(expense, shares=[]).pk)
        self.assertEqual(unallocated.unallocated_amount, Decimal("-100"))
        self.assertEqual(self.plan(expense, shares=[]).pk, unallocated.pk)
        with self.assertRaises(ValidationError):
            self.plan(expense, shares=[], basis="复用相同请求键时改了依据")
        duplicate = self.expense(expense_key="改名的原费用", source_version_key="2")
        with self.assertRaises(ValidationError):
            self.plan(duplicate, "other-origin")

    def test_latest_confirmed_financial_source_required_at_allocation_confirmation(self):
        original = self.expense()
        draft = self.plan(original)
        corrected = self.expense(source_version_key="2", supersedes_id=original.pk, correction_reason="核对房租", amount="900.00")
        with self.assertRaises(ValidationError):
            confirm_expense_allocation(draft.pk)
        selected = self.plan(corrected, "replace-stale", [{"project_id": self.projects[0].pk, "amount": "400"}],
                             supersedes_id=draft.pk, correction_reason="采用新费用版本")
        confirm_expense_allocation(selected.pk)
        self.assertEqual(selected.expense_root_id, original.pk)
        self.assertEqual(selected.expense_input_id, corrected.pk)
        self.assertEqual(selected.unallocated_amount, Decimal(500))

    def test_preview_routes_disclose_frozen_share_and_month_adopts_only_selected_brand(self):
        expense = self.expense()
        factory = RequestFactory()
        query = {"period_month": self.month.isoformat()}
        choices = json.loads(shared_expenses.__wrapped__(factory.get("/preview", query)).content)
        self.assertEqual(choices["expense_options"][0]["id"], expense.pk)
        self.assertIsNone(choices["expense_options"][0]["latest_allocation_id"])
        response = shared_expenses.__wrapped__(factory.post("/preview", {
            "expense_input_id": expense.pk, "request_key": "preview-split", "basis": "财务凭证已核对",
            "shares": [{"project_id": self.projects[0].pk, "amount": "40.25"}],
        }, content_type="application/json"))
        record = json.loads(response.content)
        self.assertEqual(record["unallocated_amount"], "959.75")
        result = confirm_allocation_view.__wrapped__(factory.post("/preview", {}, content_type="application/json"), record["id"])
        self.assertTrue(json.loads(result.content)["is_current"])
        month_data = {"project_id": self.projects[0].pk, "period_month": self.month.isoformat()}
        selected = json.loads(month_results.__wrapped__(factory.get("/preview", month_data)).content)
        self.assertEqual(selected["shared_expenses"][0]["amount"], "40.25")
        rejected = json.loads(month_results.__wrapped__(factory.get("/preview", {**month_data, "project_id": self.projects[1].pk})).content)
        self.assertEqual(rejected["shared_expenses"], [])
        body = {
            **month_data, "project_version_id": self.versions[0].pk,
            "shared_expense_sources": [{"expense_allocation_id": record["id"], "component_code": "MANAGEMENT_COST"}],
        }
        month_results.__wrapped__(factory.post("/preview", body, content_type="application/json"))
        results = json.loads(month_results.__wrapped__(factory.get("/preview", month_data)).content)["results"]
        self.assertEqual(results[0]["shared_expense_evidence"], [{
            "expense_allocation_id": record["id"], "expense_key": "共享租金", "revision_no": 1,
            "amount": "40.25", "component_code": "MANAGEMENT_COST",
        }])

    def test_same_expense_share_cannot_enter_two_cost_components(self):
        plan = confirm_expense_allocation(self.plan(self.expense()).pk)
        with self.assertRaises(ValidationError):
            record_month_result(
                project_id=self.projects[0].pk, project_version_id=self.versions[0].pk, period_month=self.month,
                shared_expense_sources=[{"expense_allocation_id": plan.pk, "component_code": code}
                                        for code in ("BUSINESS_COST", "MANAGEMENT_COST")],
            )
        self.assertEqual(ExpenseAllocation.objects.count(), 1)

    def test_small_currency_amounts_keep_exact_cent_balance(self):
        source = self.expense(amount="0.30")
        record = self.plan(source, shares=[{"project_id": self.projects[0].pk, "amount": "0.10"}])
        self.assertEqual(confirm_expense_allocation(record.pk).unallocated_amount, Decimal("0.20"))
