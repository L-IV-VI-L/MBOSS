"""普通财务的跨项目、跨月与截至日核对，同时验证字段与原单授权。"""

from datetime import date

from django.test import TestCase, override_settings

from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services import receivables
from apps.finance.tests import test_project_income_workbench as ledger
from apps.finance.tests import test_cash_invoice_reconciliation as cash_fixture
from apps.finance.tests import test_invoice_progress as invoice_fixture
from apps.finance.tests.test_receivables import ReceivableFixtures
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class FinanceAnalysisTests(TestCase):
    setUp = ledger.ProjectIncomeLedgerTests.setUp
    add_version = ledger.ProjectIncomeLedgerTests.add_version
    settlement = ledger.ProjectIncomeLedgerTests.settlement
    post = ledger.ProjectIncomeLedgerTests.post
    debt = ledger.ProjectIncomeLedgerTests.debt
    issue = cash_fixture.CashInvoiceTests.issue
    cash = ReceivableFixtures.cash
    income = ledger.ProjectIncomeLedgerTests.income

    def query(self, board, pk=None, **filters):
        url = f"/api/finance/analytics/{board}/"
        if pk:
            url += f"{pk}/"
        return self.client.get(
            url, {"start_month": "2026-08", "end_month": "2026-09", **filters}
        )

    def reader(self, name, departments, restrictions=None, company_resources=()):
        resources = (
            "finance.reconciliation",
            "finance.income",
            "finance.invoice",
            "finance.receipt",
            "finance.receivable",
            "pm.project",
        )
        user = create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username=name,
            password=PASSWORD,
            department=self.department,
            department_ids=departments,
            rights=dict.fromkeys(resources, "view"),
            menus=("finance.reconciliation",),
            read_fields=restrictions,
            company_resources=company_resources,
        )
        self.assertEqual(sign_in(self.client, user.username).status_code, 200)

    def test_income_invoices_period_paging_filter_and_source(self):
        one, two = self.projects
        source = self.settlement(
            "AUG", settlement_amount="1000", settled_at="2026-09-01T00:01:00+08:00"
        )
        self.issue(source, date(2026, 8, 30), "BLUE-1", "600")
        self.issue(source, date(2026, 9, 5), "BLUE-2", "400")
        self.p = two
        self.settlement("OTHER", settlement_amount="800")
        self.reader("board_both", [one.department_id, two.department_id])
        board = self.query("income-invoice", page_size=1).json()
        self.assertEqual((board["count"], len(board["results"])), (2, 1))
        self.assertEqual(
            board["totals"],
            {"income": "1800.00", "invoiced": "1000.00", "difference": "800.00"},
        )
        self.assertEqual([r["income"] for r in board["trend"]], ["800.00", "1000.00"])
        selected = self.query(
            "income-invoice", department_id=one.department_id, project_name=one.name
        ).json()
        self.assertEqual(
            (selected["count"], selected["totals"]["difference"]), (1, "0.00")
        )
        detail = self.query("income-invoice", one.pk).json()
        self.assertEqual(
            {r["label"] for r in detail["results"]}, {"AUG", "BLUE-1", "BLUE-2"}
        )
        self.assertEqual(
            self.query("income-invoice", start_month="2023-01").status_code, 400
        )

    def test_overview_compares_same_projects_but_uses_each_event_month(self):
        """首月部分开票到账、次月补票及退款，各月凭据只进入自己的指标。"""
        first = self.projects[0]
        source = self.settlement("FINAL", settlement_amount="1000")
        self.issue(source, date(2026, 8, 10), "FIRST", "600")
        self.issue(source, date(2026, 9, 1), "LATER", "400")
        self.cash(first, "BANK", date(2026, 8, 15), "650")
        self.cash(first, "REFUND", date(2026, 9, 2), "-50", related="BANK")
        self.p = self.projects[1]
        self.settlement("OTHER-FINAL", settlement_amount="800")
        self.cash(self.p, "OTHER-BANK", date(2026, 8, 15), "300")
        # 结算与发票可读全公司，到账仅限本部门。所有首页数均限于同一项目交集。
        self.reader("home_reader", [first.department_id],
                    company_resources=("finance.reconciliation", "finance.income", "finance.invoice", "pm.project"))
        report = self.query("overview").json()
        self.assertEqual([r["project_id"] for r in report["results"]], [first.pk])
        self.assertEqual(report["totals"], dict(income="1000.00", invoiced="1000.00", cash="650.00", refunds="50.00"))
        august, september = report["trend"]
        self.assertEqual((august["invoiced"], september["invoiced"]), ("600.00", "400.00"))
        self.assertEqual((september["cash"], september["refunds"]), ("0.00", "50.00"))
        detail = self.query("overview", first.pk, start_month="2026-09").json()
        self.assertEqual({(r["label"], r["amount"]) for r in detail["results"]},
                         {("LATER", "400.00"), ("REFUND", "-50.00")})
        for metric, label, count in (("income", "FINAL", 1), ("cash", "BANK", 1), ("invoiced", "LATER", 2)):
            sources = self.query("overview", first.pk, source_metric=metric, page_size=1).json()
            self.assertEqual((sources["count"], sources["results"][0]["label"]), (count, label))
            self.assertEqual(sources["totals"], report["totals"])
        next_invoice = self.query("overview", first.pk, source_metric="invoiced", page=2, page_size=1).json()
        self.assertEqual(next_invoice["results"][0]["label"], "FIRST")
        self.assertEqual(self.query("overview", first.pk, source_metric="balance").status_code, 400)
        self.assertEqual(self.query("overview", self.p.pk).status_code, 403)

    def test_broad_report_scope_intersects_narrow_invoice_scope(self):
        self.reader(
            "cross_scope",
            [self.department.pk],
            company_resources=(
                "finance.reconciliation",
                "finance.income",
                "pm.project",
            ),
        )
        result = self.query("income-invoice").json()
        self.assertEqual([r["project_id"] for r in result["results"]], [self.p.pk])
        self.assertEqual(
            result["departments"],
            [{"id": self.department.pk, "name": self.department.name}],
        )
        self.assertEqual(
            self.query("income-invoice", self.projects[1].pk).status_code, 403
        )

    def test_refunds_reversals_and_independent_cutoff(self):
        august = date(2026, 8, 20)
        september = date(2026, 9, 3)
        debt = self.debt("AR-CASE")
        pay = self.cash(self.p, "PAY", august, "500")
        self.cash(self.p, "LOOSE", august, "30")
        allocation = receivables.allocate_receivable(
            debt.pk,
            request_key="part",
            receipt_id=pay.pk,
            effective_on=august,
            amount="300",
        )
        refund = self.cash(self.p, "REFUND", september, "-150", related="PAY")
        receivables.reverse_receivable(
            debt.pk,
            request_key="reverse",
            allocation_id=allocation.pk,
            effective_on=september,
            amount="150",
            refund_id=refund.pk,
        )
        self.reader("cash_board", [self.department.pk])
        data = self.query("collections", as_of="2026-08-31").json()
        self.assertEqual(
            data["totals"],
            dict(
                cash="530.00",
                refunds="150.00",
                net_cash="380.00",
                applied="150.00",
                unapplied="230.00",
                balance="700.00",
            ),
        )
        self.assertEqual(
            (data["trend"][1]["balance"], data["trend"][1]["unapplied"]),
            ("850.00", "230.00"),
        )
        self.assertEqual(data["count"], 1)
        detail = self.query("collections", self.p.pk, as_of="2026-08-31").json()
        self.assertEqual(
            {r["kind"] for r in detail["results"]},
            {"到账", "退款", "核销", "冲回", "截至日未核销", "截至日应收余额"},
        )
        balances = self.query("collections", self.p.pk, source_metric="balance", as_of="2026-08-31").json()
        self.assertEqual({r["kind"] for r in balances["results"]}, {"核销", "截至日应收余额"})
        self.assertEqual(balances["totals"]["balance"], "700.00")
        original = self.client.get(f"/api/finance/receipts/{refund.pk}/")
        self.assertEqual(original.status_code, 200)
        self.assertEqual(
            (original.json()["collection_amount"], original.json()["actions"]),
            ("-150.00", []),
        )
        self.assertEqual(
            self.query("collections", self.projects[1].pk).status_code, 403
        )
        self.assertEqual(
            self.query("collections", department_id=self.other.pk).status_code, 403
        )

    def test_historical_scope_and_readable_source_fields(self):
        source = self.settlement("FROZEN")
        SettlementFeedback.objects.filter(pk=source.pk).update(
            confirmed_department=self.other
        )
        self.reader("only_current", [self.department.pk])
        self.assertEqual(self.query("income-invoice").status_code, 403)
        self.assertEqual(self.query("income-invoice", self.p.pk).status_code, 403)
        self.assertEqual(self.query("overview").status_code, 403)
        self.reader(
            "hidden_amount",
            [self.department.pk, self.other.pk],
            {"finance.receivable": ["id", "balance", "project_id"]},
        )
        self.assertEqual(self.query("collections").status_code, 403)
        # 首页只比较现金流入、开票和结款，不借用应收余额字段。
        self.assertEqual(self.query("overview").status_code, 200)
        self.reader(
            "hidden_receipt", [self.department.pk, self.other.pk],
            {"finance.receipt": ["id", "project_id", "occurred_at", "status_code"]},
        )
        self.assertEqual(self.query("overview").status_code, 403)

    def test_missing_duplicate_and_same_number_across_months(self):
        a = self.settlement(
            "A", settled_at="2026-08-31T23:59:59+08:00", settlement_amount="0"
        )
        b = self.settlement(
            "B", settled_at="2026-09-01T00:00:00+08:00", settlement_amount="200"
        )
        # 模拟早期导入的独立反馈链，不能因重复号码跨了月就当作同月冲突。
        SettlementFeedback.objects.filter(pk=b.pk).update(
            financial_record_key=a.financial_record_key
        )
        board = self.query("income-invoice").json()
        self.assertEqual([row["income"] for row in board["trend"]], ["0.00", "200.00"])
        c = self.settlement(
            "C", settled_at="2026-09-02T00:00:00+08:00", settlement_amount="100"
        )
        SettlementFeedback.objects.filter(pk=c.pk).update(
            financial_record_key=a.financial_record_key
        )
        board = self.query("income-invoice").json()
        self.assertIsNone(board["totals"]["income"])
        self.assertIsNone(board["trend"][1]["difference"])
        SettlementFeedback.objects.filter(pk=c.pk).update(
            financial_record_key="C", settlement_amount=None
        )
        self.assertIsNone(self.query("income-invoice").json()["totals"]["income"])

    def test_credit_reissue_and_replacement_event_month(self):
        original = self.issue(None, date(2026, 8, 1), "FIRST", "550")
        red = invoice_fixture.InvoiceProgressTests.exception(
            self, original, "credit", "RED", "200"
        )
        invoice_fixture.InvoiceProgressTests.exception(
            self, red, "reissue", "NEW", "200"
        )
        another = self.issue(None, date(2026, 8, 2), "OLD", "100")
        invoice_fixture.InvoiceProgressTests.exception(
            self, another, "replace", "REPL", "100"
        )
        board = self.query(
            "income-invoice", start_month="2026-08", end_month="2027-01"
        ).json()
        self.assertEqual(board["totals"]["invoiced"], "650.00")
        self.assertEqual(board["trend"][-1]["invoiced"], "0.00")
        detail = self.query(
            "income-invoice", self.p.pk, start_month="2027-01", end_month="2027-01"
        ).json()
        self.assertEqual(
            {(r["kind"], r["amount"]) for r in detail["results"]},
            {
                ("红冲", "-200.00"),
                ("重开", "200.00"),
                ("作废冲减", "-100.00"),
                ("换开", "100.00"),
            },
        )

    def test_receipt_frozen_department_checked_for_dashboard_and_refund_link(self):
        day = date(2026, 8, 20)
        pay = self.cash(self.p, "BANK", day, "200")
        refund = self.cash(self.p, "BACK", day, "-50", related="BANK")
        SettlementFeedback.objects.filter(pk__in=[pay.pk, refund.pk]).update(
            confirmed_department=self.other
        )
        self.reader("current_cash", [self.department.pk])
        self.assertEqual(self.query("collections").status_code, 403)
        self.assertEqual(self.query("overview").status_code, 403)
        self.assertEqual(
            self.client.get(f"/api/finance/receipts/{refund.pk}/").status_code, 403
        )
