"""正式入口的改错、幂等、审批轮次以及保留历史余额。"""

from datetime import date
from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import FinancialAction, Receivable, Reimbursement
from apps.finance.tests import test_workbench
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class FinancialActionTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    ar_body = test_workbench.FinanceWorkbenchTests.ar_body

    def do(self, path, action, key, changes=None, *, version=None, expected=204):
        token = version or self.client.get(path).json()["action_version"]
        body = {"action_version": token, "request_key": key, **(changes or {})}
        response = submit(self.client, path + action + "/", body)
        self.assertEqual(response.status_code, expected)
        return token

    def expense(self):
        hire_employee(
            full_name="演练申请人",
            employee_no="TEST-EXP-1",
            hired_on=date(2026, 8, 1),
            assignment=AssignmentDetails(
                department_id=self.department.pk, employment_type_code=Assignment.EmploymentType.REGULAR
            ),
        )
        url = "/api/finance/reimbursements/"
        body = {
            "company_name": "测试公司",
            "department_id": self.department.pk,
            "applicant_id": Employee.objects.get().pk,
            "voucher_no": "EX-01",
            "attachment_count": 0,
            "reimbursement_date": "2026-08-03",
            "request_key": "create-exp",
            "lines": [{"category_code": "MANAGEMENT", "subcategory_code": "OFFICE", "amount": "20.20"}],
        }
        self.assertEqual(submit(self.client, url, body).status_code, 204)
        return url + str(Reimbursement.objects.get().pk) + "/", body

    def test_expense_return_edit_resubmit_approve_and_replay(self):
        path, body = self.expense()
        version = self.do(path, "submit", "submit-1")
        self.do(path, "submit", "submit-1", version=version)
        self.do(path, "finance_approve", "out-of-order", expected=400)
        stale = self.do(path, "dept_approve", "dept-1")
        self.do(path, "send_back", "back", {"correction_reason": "补充明细"})
        edit = {k: v for k, v in body.items() if k not in ("request_key", "department_id", "applicant_id")}
        edit["lines"][0]["amount"] = "31.80"
        self.do(path, "edit", "edit-1", edit)
        self.do(path, "submit", "submit-2")
        self.do(path, "dept_approve", "stale", version=stale, expected=400)
        for action in ("dept_approve", "lead_approve", "finance_approve", "general_approve"):
            self.do(path, action, action + "-2")
        detail = self.client.get(path).json()
        self.assertEqual((detail["status_code"], detail["approval_round"]), ("APPROVED", 2))
        snapshots = list(
            FinancialAction.objects.filter(action="submit").order_by("round_no").values_list("snapshot", flat=True)
        )
        self.assertEqual([s["total_amount"] for s in snapshots], ["20.20", "31.80"])
        self.assertEqual(len(detail["approval_history"]), 9)
        self.assertNotIn("edit", detail["actions"])

    def test_legacy_other_expense_is_completed_before_a_new_approval_round(self):
        path, body = self.expense()
        row = Reimbursement.objects.get()
        row.lines.update(subcategory_code="OTHER", remark="　")
        self.do(path, "submit", "missing-note", expected=400)
        row.refresh_from_db()
        self.assertEqual((row.status_code, row.approval_round), ("DRAFT", 0))
        changes = {k:v for k,v in body.items() if k not in ("request_key", "department_id", "applicant_id")}
        changes["lines"] = [{**body["lines"][0], "subcategory_code":"OTHER", "remark":"样品退运费"}]
        self.do(path, "edit", "complete-note", changes)
        self.do(path, "submit", "first-round")
        snapshot = FinancialAction.objects.get(action="submit", object_id=row.pk).snapshot
        self.assertEqual(snapshot["lines"][0]["remark"], "样品退运费")

    def test_reimbursement_edit_requires_all_original_lines_before_offering_total(self):
        """局部可见的原单仍可查详情，列表和详情均按与提交一致的范围提供整单编辑。"""
        path, body = self.expense()
        edit = {k:v for k,v in body.items() if k not in ("request_key", "department_id", "applicant_id")}
        edit["lines"] = [*edit["lines"], {**edit["lines"][0], "project_id":self.projects[1].pk, "amount":"0.01"}]
        self.do(path, "edit", "add-other-project", edit)
        code = "finance.reimbursement"
        for name, departments, can_edit in (
            ("partial_total", [self.department.pk], False),
            ("whole_total", [self.department.pk, self.other.pk], True),
        ):
            actor = create_operator(admin=self.admin, catalog=get_catalog(), username=name, password=PASSWORD,
                department=self.department, department_ids=departments, menus={code}, rights={code:"view edit"})
            self.assertEqual(sign_in(self.client, actor.username).status_code, 200)
            detail = self.client.get(path).json()
            listed = self.client.get("/api/finance/reimbursements/").json()["results"][0]
            self.assertEqual(len(detail["lines"]), 2 if can_edit else 1)
            for representation in (detail, listed):
                self.assertEqual("edit" in representation["actions"], can_edit)
                self.assertEqual("edit" in representation["action_fields"], can_edit)
            self.do(path, "edit", name+"-save", edit, expected=204 if can_edit else 403)

    def test_discard_only_unsubmitted_and_withdraw_stays_auditable(self):
        path, _ = self.expense()
        self.do(path, "submit", "submit")
        self.do(path, "withdraw", "withdraw", {"correction_reason": "补填"})
        self.do(path, "discard", "bad-discard", expected=400)
        self.assertEqual(self.client.get(path).json()["status_code"], "DRAFT")

    def test_edit_keeps_registered_names_after_renaming_and_validates_changed_date(self):
        path, body = self.expense()
        Employee.objects.filter(pk=body["applicant_id"]).update(full_name="新姓名")
        self.department.name = "新部门名称"
        self.department.save(update_fields=["name"])
        edit = {k: v for k, v in body.items() if k not in ("request_key", "department_id", "applicant_id")}
        self.do(path, "edit", "before-hire", {**edit, "reimbursement_date": "2026-07-31"}, expected=400)
        self.do(path, "edit", "valid-date", {**edit, "reimbursement_date": "2026-08-04"})
        detail = self.client.get(path).json()
        self.assertEqual((detail["applicant_name_snapshot"], detail["department_name_snapshot"],
                          detail["reimbursement_date"]), ("演练申请人", "业务一部", "2026-08-04"))

    def test_delete_unused_draft_releases_voucher_and_keeps_audit(self):
        path, body = self.expense()
        token = self.do(path, "discard", "discard")
        self.do(path, "discard", "discard", version=token)
        self.assertEqual(self.client.get("/api/finance/reimbursements/").json()["count"], 0)
        self.assertEqual(
            submit(self.client, "/api/finance/reimbursements/", {**body, "request_key": "recreate"}).status_code, 204
        )
        self.assertEqual(FinancialAction.objects.filter(action="discard").count(), 1)

    def test_ar_asof_and_allocation_after_principal_increase(self):
        body = self.ar_body(self.projects[0])
        self.assertEqual(submit(self.client, self.url, body).status_code, 204)
        pk = Receivable.objects.get().pk
        path = self.url + str(pk) + "/"
        self.assertEqual(submit(self.client, path + "confirm/", {}).status_code, 204)
        self.do(
            path,
            "correct_amount",
            "up",
            {"corrected_amount": "1300", "effective_on": "2026-08-03", "correction_reason": "原单少录"},
        )
        self.assertEqual(self.client.get(path, {"as_of": "2026-08-02"}).json()["balance"], "1000.00")
        self.assertEqual(self.client.get(path, {"as_of": "2026-08-03"}).json()["balance"], "1300.00")
        cash = "/api/finance/receipts/"
        self.assertEqual(
            submit(
                self.client,
                cash,
                {
                    "request_key": "cash",
                    "project_id": body["project_id"],
                    "financial_record_key": "bank",
                    "collection_amount": "1400",
                    "occurred_at": "2026-08-03T12:00:00+08:00",
                    "business_period_month": "2026-08-01",
                    "settlement_period_month": "2026-08-01",
                },
            ).status_code,
            204,
        )
        receipt = SettlementFeedback.objects.get()
        cashpath = cash + str(receipt.pk) + "/"
        self.assertEqual(submit(self.client, cashpath + "confirm/", {}).status_code, 204)
        self.assertEqual(
            submit(
                self.client,
                path + "allocate/",
                {"receipt_id": receipt.pk, "request_key": "apply", "effective_on": "2026-08-04", "amount": "1200"},
            ).status_code,
            204,
        )
        self.do(
            path,
            "correct_amount",
            "down",
            {"corrected_amount": "800", "effective_on": "2026-08-03", "correction_reason": "冲突"},
            expected=400,
        )
        self.do(
            cashpath,
            "revise",
            "revise",
            {
                "collection_amount": "1220",
                "occurred_at": "2026-08-03T13:00:00+08:00",
                "business_period_month": "2026-08-01",
                "settlement_period_month": "2026-08-01",
                "correction_reason": "银行更正",
            },
        )
        correction = SettlementFeedback.objects.get(revision_no=2)
        self.assertEqual(submit(self.client, cash + str(correction.pk) + "/confirm/", {}).status_code, 400)
