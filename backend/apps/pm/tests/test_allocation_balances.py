"""核对经营看板按已记录范围展示分摊余额和来源更正。"""

from base64 import b64encode
from datetime import date, datetime
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee, RecordStatus
from apps.hr.services.payroll_crypto import seal_payroll_payload
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.services.expense_allocation import confirm_expense_allocation, record_expense_allocation
from apps.pm.services.finance_inputs import confirm_expense_input, record_expense_input


URL = "/api/preview/project-overview/allocation-balances/"


@override_settings(
    ROOT_URLCONF="apps.pm.tests.project_overview_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
    MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"a" * 32).decode()},
)
class AllocationBalanceTests(TestCase):
    month = date(2026, 11, 1)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="balances-a", name="分摊运营部")
        cls.other_department = Department.objects.create(code="balances-b", name="其他部门")
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="分摊样例客户",
            create_request_key="balances-client", create_request_fingerprint="a" * 64,
        )
        cls.projects = []
        for number in (1, 2, 3):
            project = Project.objects.create(
                client=client, project_code=f"P202611{number:04d}", code_month=cls.month, sequence_no=number,
                name=f"分摊样例品牌 {number}", department=cls.department, starts_on=cls.month,
                create_request_key=f"balances-project-{number}", create_request_fingerprint="b" * 64,
            )
            ProjectVersion.objects.create(
                project=project, revision_no=1, department=cls.department, department_name_snapshot=cls.department.name,
                project_name_snapshot=project.name, project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
                effective_from_at=datetime(2026, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai")),
            )
            cls.projects.append(project)

    def report(self, **scope):
        response = self.client.get(URL, {"period_month": self.month, **scope})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _expense(self, key, amount, *, confirm=True, **fields):
        data = {"expense_key": key, "source_record_key": key, "source_version_key": "1", "period_month": self.month,
                "expense_category_code": "RENT", "amount": amount, "assignment_code": "SHARED", **fields}
        expense = record_expense_input(**data)
        return confirm_expense_input(expense.pk) if confirm else expense

    def _plan(self, expense, *, share=None, previous=None, confirm=True):
        plan = record_expense_allocation(
            expense_input_id=expense.pk, request_key=f"plan-{expense.pk}-{previous.pk if previous else 0}",
            basis="经办人核对分摊金额", shares=[{"project_id": self.projects[0].pk, "amount": share}] if share else [],
            supersedes_id=previous.pk if previous else None, correction_reason="重新核对分摊" if previous else None,
        )
        return confirm_expense_allocation(plan.pk) if confirm else plan

    def _cost(self, name, amount, *, previous=None, confirm=True):
        employee = previous.employee if previous else Employee.objects.create(full_name=name)
        revision = previous.revision_no + 1 if previous else 1
        encrypted, version = seal_payroll_payload(
            {"cost_amount": amount}, purpose="employee-month-cost", identity=[employee.pk, self.month.isoformat(), revision],
        )
        return EmployeeMonthCost.objects.create(
            employee=employee, department=self.department, period_month=self.month, revision_no=revision, supersedes=previous,
            cost_basis_code="GROSS_PLUS_EMPLOYER_SOCIAL", input_manifest_digest="c" * 64, amount_ciphertext=encrypted, key_version=version,
            status_code=RecordStatus.CONFIRMED if confirm else RecordStatus.DRAFT, confirmed_at=timezone.now() if confirm else None,
        )

    def _batch(self, code, sources, *, department=None, previous=None, confirm=True):
        batch = record_labor_allocation_batch(
            batch_code=code, period_month=self.month, rule_version="人工核对依据",
            coverage_code="DEPARTMENT" if department else "COMPANY", department_id=department.pk if department else None,
            sources=[{"employee_month_cost_id": cost.pk, "personnel_group_code": "HOST",
                      "basis_note": "明确分摊范围", "destinations": destinations} for cost, destinations in sources],
            supersedes_id=previous.pk if previous else None, change_reason="新确认人员成本" if previous else None,
        )
        return confirm_labor_allocation_batch(batch.pk) if confirm else batch

    def test_expenses_keep_current_plans_separate_from_pending_unassigned_and_credits(self):
        original = self._expense("confirmed-rent", "1000.00", department_id=self.department.pk)
        first = self._plan(original, share="600.00")
        pending = self._expense("awaiting-plan", "20.00", department_id=self.department.pk)
        no_owner = self._expense("awaiting-owner", "12.00", department_id=self.other_department.pk, assignment_code="UNASSIGNED")
        credit = self._expense("credit", "-50.00", department_id=self.other_department.pk)
        self._plan(credit)
        zero = self._expense("verified-zero", "0.00")
        self._plan(zero)
        self._expense("direct", "999.00", assignment_code="DIRECT", department_id=self.department.pk, project_id=self.projects[0].pk)
        self._expense("draft-only", "100.00", confirm=False)

        expenses = self.report()["expenses"]
        rows = {row["expense_input_id"]: row for row in expenses["items"]}
        self.assertEqual(set(rows), {original.pk, pending.pk, no_owner.pk, credit.pk, zero.pk})
        self.assertEqual(expenses["known_unallocated_subtotal"], "350.00")
        self.assertEqual((expenses["pending_count"], expenses["unassigned_count"]), (1, 1))
        self.assertEqual((rows[pending.pk]["status_code"], rows[pending.pk]["unallocated_amount"]), ("PLAN_PENDING", None))
        self.assertEqual((rows[no_owner.pk]["status_code"], rows[no_owner.pk]["source_amount"]), ("UNASSIGNED", "12.00"))
        self.assertEqual((rows[zero.pk]["status_code"], rows[zero.pk]["unallocated_amount"]), ("CONFIRMED", "0.00"))
        self.assertEqual(self.report(department_id=self.other_department.pk)["expenses"]["known_unallocated_subtotal"], "-50.00")

        second = self._plan(original, share="900.00", previous=first, confirm=False)
        self.assertEqual(self.report(department_id=self.department.pk)["expenses"]["known_unallocated_subtotal"], "400.00")
        confirm_expense_allocation(second.pk)
        self.assertEqual(self.report(department_id=self.department.pk)["expenses"]["known_unallocated_subtotal"], "100.00")
        changed = self._expense(
            "confirmed-rent", "1200.00", department_id=self.department.pk, supersedes_id=original.pk,
            source_version_key="2", correction_reason="原费用调整", confirm=False,
        )
        self.assertEqual(self.report(department_id=self.department.pk)["expenses"]["known_unallocated_subtotal"], "100.00")
        confirm_expense_input(changed.pk)
        stale = self.report(department_id=self.department.pk)["expenses"]
        row = next(item for item in stale["items"] if item["expense_input_id"] == changed.pk)
        self.assertIsNone(stale["known_unallocated_subtotal"])
        self.assertEqual(row["review_reason"], "EXPENSE_SOURCE_REVISED")
        self.assertEqual((row["expense_revision_no"], row["previous_allocation_id"], row["unallocated_amount"]), (2, second.pk, None))
        replacement = self._plan(changed, share="900.00", previous=second)
        repaired = self.report(department_id=self.department.pk)["expenses"]
        self.assertEqual(repaired["known_unallocated_subtotal"], "300.00")
        self.assertIn(replacement.pk, [item["allocation_id"] for item in repaired["items"]])

    def test_alias_only_blocks_after_the_conflicting_original_is_confirmed(self):
        source = self._expense("original-line", "20.00", source_record_key="original_%")
        self._plan(source)
        independent = self._expense("independent-expense-key", "10.00", source_record_key="original-X")
        alias = self._expense("other-expense-key", "20.00", source_record_key="ORIGINAL_%", source_version_key="alias", confirm=False)
        self.assertEqual(self.report()["expenses"]["known_unallocated_subtotal"], "20.00")
        confirm_expense_input(alias.pk)
        report = self.report()["expenses"]
        self.assertIsNone(report["known_unallocated_subtotal"])
        self.assertEqual({row["expense_input_id"]: row["review_reason"] for row in report["items"]}, {
            source.pk: "EXPENSE_SOURCE_ALIAS", alias.pk: "EXPENSE_SOURCE_ALIAS", independent.pk: None,
        })
        self.assertEqual(report["needs_review_count"], 2)

    def test_labor_batch_scope_and_freshness_preserve_unallocated_amount_and_rounding_separately(self):
        cost = self._cost("公司样例人员", "100.01")
        company_source = {"project_id": self.projects[0].pk, "allocated_amount": "45.00"}
        company = self._batch("company", [(cost, [company_source])])
        tiny = self._cost("部门尾差样例人员", "0.01")
        fractions = [{"project_id": row.pk, "numerator": "1", "denominator": "3"} for row in self.projects]
        department = self._batch("department", [(tiny, fractions)], department=self.department)
        before = self.report()["labor"]
        self.assertEqual((before["known_unallocated_subtotal"], before["known_rounding_subtotal"]), ("55.01", "0.01"))
        scoped = self.report(department_id=self.department.pk)["labor"]
        self.assertEqual([row["id"] for row in scoped["items"]], [department.pk])
        self.assertEqual((scoped["known_unallocated_subtotal"], scoped["known_rounding_subtotal"]), ("0.00", "0.01"))
        self.assertIsNone(self.report(department_id=self.other_department.pk)["labor"]["known_unallocated_subtotal"])

        newer = self._cost("公司样例人员", "120.00", previous=cost, confirm=False)
        self.assertEqual(self.report()["labor"]["known_unallocated_subtotal"], "55.01")
        newer.status_code = RecordStatus.CONFIRMED
        newer.confirmed_at = timezone.now()
        newer.save(update_fields=["status_code", "confirmed_at"])
        stale = self.report()["labor"]
        self.assertEqual((stale["known_unallocated_subtotal"], stale["needs_review_count"]), ("0.00", 1))
        company_row = next(row for row in stale["items"] if row["id"] == company.pk)
        self.assertEqual((company_row["status_code"], company_row["unallocated_total"]), ("NEEDS_REVIEW", "55.01"))
        draft = self._batch("company", [(newer, [company_source])], previous=company, confirm=False)
        self.assertEqual(self.report()["labor"]["known_unallocated_subtotal"], "0.00")
        confirm_labor_allocation_batch(draft.pk)
        current = self.report()["labor"]
        self.assertEqual((current["known_unallocated_subtotal"], current["needs_review_count"]), ("75.00", 0))
        self.assertEqual({row["id"] for row in current["items"]}, {draft.pk, department.pk})

    def test_rejects_brand_and_non_month_filters(self):
        for query in ({"period_month": self.month, "project_id": self.projects[0].pk}, {"period_month": "2026-11-12"},
                      {"period_month": self.month, "department_id": "-2"}):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(URL, query).status_code, 400)
