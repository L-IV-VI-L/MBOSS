"""工作台终审、分次付款和项目成本闭环；各费用按实际支付月归集。"""
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.declaration import EXPENSE_CREATE, LINE_KEYS
from apps.finance.models import FinancialAction, Reimbursement, ReimbursementPaymentLine
from apps.finance.tests import test_workbench, test_workbench_actions
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.pm.finance_input_models import ExpenseInput
from apps.pm.models import ProjectVersion
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ReimbursementPaymentTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    do = test_workbench_actions.FinancialActionTests.do

    def prepare(self, lines=None):
        job = hire_employee(full_name="付款演练", employee_no="F04-PAY", hired_on=date(2026,8,1),
                            assignment=AssignmentDetails(department_id=self.department.pk, employment_type_code=Assignment.EmploymentType.REGULAR))
        for project in self.projects:
            at = timezone.make_aware(datetime(2026,8,1))
            ProjectVersion.objects.create(project=project, revision_no=1, department=project.department,
                department_name_snapshot=project.department.name, project_name_snapshot=project.name, project_status_code=project.status_code,
                effective_from_at=at, recorded_at=at)
        base = "/api/finance/reimbursements/"
        if lines is None:
            lines = [{"category_code":"MANAGEMENT","subcategory_code":"TRAVEL","amount":amount,"project_id":project}
                     for amount, project in (("100.00",self.projects[0].pk), ("50.00",None), ("10.00",None))]
        data = dict(company_name="合成公司",department_id=self.department.pk,applicant_id=job.employee_id,voucher_no="TEST-F04-PAY",
                    reimbursement_date="2026-08-25",attachment_count=0,request_key="f04-create",lines=lines)
        self.assertEqual(submit(self.client,base,data).status_code,204)
        path = base + str(Reimbursement.objects.get().pk) + "/"
        self.do(path,"submit","round-start")
        self.do(path,"send_back","round-return",{"correction_reason":"复核行来源"})
        self.do(path,"submit","round-2")
        for command in ("dept_approve","lead_approve","finance_approve","general_approve"):
            self.do(path,command,command)
        self.assertFalse(ExpenseInput.objects.exists())
        return path

    @staticmethod
    def pay(line, amount, reference, day):
        return dict(approved_line_no=str(line), paid_amount=amount, payment_reference=reference, paid_on=day, expense_category_code="TRAVEL")

    def test_month_end_approval_cost_enters_project_only_on_next_month_payment(self):
        """8 月终审确定可付金额，项目月结只在 9 月实际支付后采用对应费用。"""
        project = self.projects[0]

        def close_review(month):
            response = self.client.get("/api/pm/close-reviews/", {"period_month": month})
            self.assertEqual(response.status_code, 200)
            return next(row for row in response.json()["results"] if row["project_name"] == project.name)

        approved_at = datetime.fromisoformat("2026-08-31T23:59:59+08:00")
        with patch("django.utils.timezone.now", return_value=approved_at):
            path = self.prepare()
            approval = FinancialAction.objects.get(action="general_approve")
            self.assertEqual(approval.created_at, approved_at)
            self.assertEqual(self.client.get(path).json()["status_code"], "APPROVED")
            self.assertFalse(ReimbursementPaymentLine.objects.exists())
            self.assertEqual(close_review("2026-08")["expense_basis"], "")

        paid_at = datetime.fromisoformat("2026-09-01T00:01:00+08:00")
        with patch("django.utils.timezone.now", return_value=paid_at):
            self.do(path, "pay_line", "f12-next-month-pay", self.pay(1, "100.00", "BANK-SEP01", "2026-09-01"))
        payment = ReimbursementPaymentLine.objects.select_related("expense_input").get()
        self.assertEqual((payment.approval_id, payment.line_no, payment.paid_on),
                         (approval.pk, 1, date(2026, 9, 1)))
        expense = payment.expense_input
        self.assertEqual((expense.project_id, expense.period_month, expense.amount),
                         (project.pk, date(2026, 9, 1), Decimal("100.00")))
        self.assertEqual(close_review("2026-08")["expense_basis"], "")
        september = close_review("2026-09")
        self.assertEqual(september["management_expense_ids"], str(expense.pk))
        self.assertIn("100.00 付款 BANK-SEP01（2026-09-01），终审第 2 轮", september["expense_basis"])

    def test_partial_payments_and_classification(self):
        path=self.prepare()
        first=self.pay(1,"40.00","BANK-A","2026-08-31")
        token=self.do(path,"pay_line","pay-first",first)
        self.do(path,"pay_line","pay-first",first,version=token)
        self.do(path,"pay_line","pay-another-request",first)
        self.do(path,"pay_line","conflicting-voucher",{**first,"paid_amount":"39.99"},expected=400)
        self.do(path,"pay_line","too-much",self.pay(1,"60.01","BANK-B","2026-09-01"),expected=400)
        self.do(path,"pay_line","pay-next",self.pay(1,"60.00","BANK-B","2026-09-01"))
        direct=list(ExpenseInput.objects.order_by("pk").values_list("period_month","amount","project_id"))
        self.assertEqual(direct,[(date(2026,8,1),Decimal("40.00"),self.projects[0].pk), (date(2026,9,1),Decimal("60.00"),self.projects[0].pk)])
        self.do(path,"pay_line","pay-shared",self.pay(2,"50.00","BANK-B","2026-09-01"))
        self.do(path,"pay_line","pay-company",self.pay(3,"10.00","BANK-B","2026-09-01"))
        self.assertEqual(ExpenseInput.objects.count(),2)
        shared=ReimbursementPaymentLine.objects.get(line_no=2)
        company=ReimbursementPaymentLine.objects.get(line_no=3)
        for index, amount in enumerate(("20.00","30.00")):
            fields=dict(payment_line_id=shared.pk,project_id=self.projects[index].pk,share_amount=amount,correction_reason="财务确认共享分摊")
            token=self.do(path,"share_payment","split-"+amount,fields)
            self.do(path,"share_payment","split-"+amount,fields,version=token)
        self.do(path,"share_payment","split-over",{**fields,"share_amount":"30.01"},expected=400)
        self.do(path,"company_payment","company",dict(payment_line_id=company.pk,correction_reason="公司承担"))
        self.do(path,"company_payment","cross",dict(payment_line_id=shared.pk,correction_reason="错误分类"),expected=400)
        detail=self.client.get(path).json()
        self.assertEqual([entry["assignment"] for entry in detail["payment_history"]],["直接项目","直接项目","共享分摊","公司承担"])
        self.assertTrue(all(part["approval_round"]==2 for part in detail["payment_history"]))
        self.assertEqual(FinancialAction.objects.get(action="general_approve").pk,shared.approval_id)
        self.assertEqual(ExpenseInput.objects.count(),3)
        shared.refresh_from_db()
        self.assertEqual((shared.allocation.revision_no,shared.allocation.unallocated_amount),(2,0))
        self.assertEqual([(p["project_id"],p["amount"]) for p in shared.allocation.shares_snapshot],
                         [(self.projects[0].pk,"20.00"),(self.projects[1].pk,"30.00")])
        company.refresh_from_db()
        self.assertIsNone(company.expense_input_id)

    def test_picker_uses_final_snapshot_and_same_line_payments(self):
        """退回后的终审批次、分次付款和重复凭据都与实际付款入口一致。"""
        path = self.prepare()
        url = path + "payable-lines/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        initial = response.json()
        self.assertEqual([line["remaining_amount"] for line in initial["results"]], ["100.00", "50.00", "10.00"])
        self.assertEqual(self.client.get(url, {"project_id": "1"}).status_code, 400)
        # 通过独立修改活行模拟历史资料漂移，批准金额必须继续取终审快照。
        Reimbursement.objects.get().lines.filter(line_no=1).update(amount=Decimal("299.00"))
        partial = self.pay(1, "39.99", "PICKER-1", "2026-08-31")
        token = self.do(path, "pay_line", "picker-part", partial)
        self.do(path, "pay_line", "picker-part", partial, version=token)
        again = self.client.get(url).json()
        self.assertNotEqual(again["action_version"], initial["action_version"])
        line = again["results"][0]
        self.assertEqual((line["approved_amount"], line["paid_amount"], line["remaining_amount"]), ("100.00", "39.99", "60.01"))
        self.do(path, "pay_line", "picker-stale", self.pay(1, "60.01", "PICKER-2", "2026-09-01"),
                version=initial["action_version"], expected=400)
        self.do(path, "pay_line", "picker-rest", self.pay(1, "60.01", "PICKER-2", "2026-09-01"))
        self.assertEqual([line["remaining_amount"] for line in self.client.get(url).json()["results"]], ["0.00", "50.00", "10.00"])

    def test_financial_and_management_subjects_survive_approval_and_payment(self):
        """终审、付款均继承报销原行分类；历史窄科目和合法的旧组合保留原义。"""
        subjects = [
            ("FINANCIAL", "HANDLING_FEE", "手续费"),
            ("FINANCIAL", "FINANCIAL_INTEREST", "财务利息"),
            ("MANAGEMENT", "RENT_UTILITIES_RENOVATION", "房租水电及装修"),
            ("MANAGEMENT", "LIVE_PROPS_PURCHASE", "直播及道具采购"),
            ("SALES", "LIVE_SUPPLIES", "直播耗材采购"),
            ("MANAGEMENT", "RENT_UTILITIES", "房租及水电"),
        ]
        path = self.prepare([{"project_id":self.projects[0].pk, "category_code":first,
                              "subcategory_code":second, "amount":"8.50"} for first, second, _ in subjects])
        expected = [(first, second) for first, second, _ in subjects]
        for event in FinancialAction.objects.filter(action__in=("submit", "general_approve")):
            frozen = sorted(event.snapshot["lines"], key=lambda line: line["line_no"])
            self.assertEqual([(line["category_code"], line["subcategory_code"]) for line in frozen], expected)
        options = self.client.get(path + "payable-lines/").json()["results"]
        self.assertEqual([line["subcategory"] for line in options], [label for _, _, label in subjects])
        for number in (1, 2):
            payload = {**self.pay(number, "8.50", "FIN10-BANK", "2026-09-01"), "expense_category_code":"OTHER"}
            self.do(path, "pay_line", f"subject-{number}", payload)
        history = self.client.get(path).json()["payment_history"]
        self.assertEqual([(line["category_code"], line["subcategory_code"]) for line in history], expected[:2])
        self.assertEqual(list(ExpenseInput.objects.values_list("expense_category_code", flat=True)), ["OTHER", "OTHER"])

    def test_picker_checks_action_amount_and_allocation_scope(self):
        path = self.prepare()
        self.do(path, "pay_line", "picker-paid", self.pay(1, "10.00", "PICKER-BANK", "2026-09-01"))
        code = "finance.reimbursement"
        keys = {*EXPENSE_CREATE, *("line_" + k for k in LINE_KEYS), "total_amount", "status_code",
                "approved_line_no", "payment_history", "paid_amount"}
        for name, dept, actions, hidden, status in (
            ("pick_reader", self.department, "view", set(), 403),
            ("pick_outside", self.other, "view pay_line", set(), 403),
            ("pick_no_number", self.department, "view pay_line", {"approved_line_no"}, 403),
            ("pick_no_amount", self.department, "view pay_line", {"paid_amount"}, 200),
            ("pick_local", self.department, "view pay_line", set(), 200),
        ):
            user = create_operator(admin=self.admin, catalog=get_catalog(), username=name, password=PASSWORD,
                department=dept, department_ids=(dept.pk,), menus={code}, rights={code:actions}, read_fields={code:keys-hidden})
            self.assertEqual(sign_in(self.client, user.username).status_code, 200)
            response = self.client.get(path + "payable-lines/")
            self.assertEqual(response.status_code, status, name)
            if status == 403:
                self.assertNotIn("results", response.json())
                if name == "pick_no_number":
                    self.do(path, "pay_line", "paper-line", self.pay(3, "1.00", "PAPER-1", "2026-09-01"))
                continue
            first, shared, _ = response.json()["results"]
            self.assertNotIn("remaining_amount", shared)
            self.assertNotIn("paid_amount", shared)
            if hidden:
                self.assertNotIn("paid_amount", first)
                self.assertNotIn("remaining_amount", first)
            else:
                self.assertEqual(first["remaining_amount"], "90.00")

    def test_payment_history_respects_each_field_and_department(self):
        path = self.prepare()
        direct = self.pay(1, "40", "HIDDEN-VOUCHER", "2026-09-01")
        self.do(path, "pay_line", "scoped-payment", direct)
        staff = User.objects.create_user("payment_staff", PASSWORD, department=self.department, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.admin, catalog=catalog, code="payment_reader", name="本部门付款查阅")
        assign_role(actor=self.admin, catalog=catalog, role_id=role.pk, user_id=staff.pk)
        keys = {*EXPENSE_CREATE, *("line_" + k for k in LINE_KEYS), "total_amount", "status_code", "payment_history", "approval_round"}
        rule = GrantRule("finance.reimbursement.action.view", "DEPT",
                         fields=tuple(FieldRule("finance.reimbursement.field." + field, "PLAIN") for field in sorted(keys)))
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=(rule,))
        reader = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(reader, staff.username).status_code, 200)
        view = reader.get(path)
        self.assertEqual(view.status_code, 200)
        # 原单两级科目已授权，因此也可在付款明细中看到；专属付款字段仍各自受控。
        self.assertEqual(view.json()["payment_history"], [{"approval_round": 2, "category_code":"MANAGEMENT",
                                                         "subcategory_code":"TRAVEL"}])
        self.assertNotIn(b"HIDDEN-VOUCHER", view.content)
        self.assertEqual(submit(reader, path + "pay_line/", {**direct, "request_key":"staff-pay","action_version":1}).status_code, 403)
