"""实际财务入口按业务月取收入，并核对跨月开票、到账、核销与月底余额。"""
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.finance.income_declaration import AMEND_FIELDS
from apps.finance.invoice_models import Invoice
from apps.finance.models import Receivable, ReceivableAllocation
from apps.finance.services.maintenance import version
from apps.finance.tests import test_workbench
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class IncomeWorkbenchTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    income = "/api/finance/income/"
    report = "/api/finance/reconciliation/"

    def post(self, url, body, expected=204):
        response = submit(self.client, url, body)
        self.assertEqual(response.status_code, expected, response.content)

    def source(self, **fields):
        values = {"project_id": self.projects[0].pk, "settlement_no": "SET-8", "business_period_month": "2026-08-01",
                  "settlement_period_month": "2026-09-01", "settled_at": "2026-09-02T10:00:00+08:00",
                  "recognized_income_amount": "1000.00", "source_reference": "双方结算单", "request_key": "income", **fields}
        self.post(self.income, values)
        self.post(self.income, values)
        self.post(self.income, {**values, "settlement_no": "SET-DIFF"}, 400)
        return SettlementFeedback.objects.get(feedback_kind_code="SETTLEMENT"), values

    def summary(self, month):
        response = self.client.get(f"{self.report}{self.projects[0].pk}/", {"period_month": month})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_omitted_settlement_field_prevents_blind_withdrawal(self):
        """实际结款有值但当前账号不能核对时，拒绝绕过前端撤销。"""
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.finance.income_declaration import SOURCE_FIELDS

        row, _ = self.source(settlement_amount="725.40")
        actor = create_operator(admin=self.admin, catalog=get_catalog(), username="income_blind", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,),
            rights={"finance.income":"view void_draft"}, menus=("finance.income",),
            read_fields={"finance.income":{*SOURCE_FIELDS, "status_code", "revision_no"}})
        self.assertEqual(sign_in(self.client, actor.username).status_code, 200)
        path = f"{self.income}{row.pk}/"
        detail = self.client.get(path).json()
        self.assertNotIn("settlement_amount", detail)
        self.assertNotIn("void_draft", detail.get("actions", []))
        self.post(path+"void_draft/", {"request_key":"no", "action_version":version(row), "correction_reason":"误录"}, 403)
        row.refresh_from_db()
        self.assertEqual(row.status_code, "DRAFT")

    def test_withdraw_income_revision_keeps_previous_month_income(self):
        """只有工作台的最新草稿可撤销；撤销后前版仍计入收入。"""
        first, values = self.source(settlement_amount="1250")
        path = f"{self.income}{first.pk}/"
        self.post(path+"confirm/", {"request_key":"sign", "action_version":version(first)})
        first.refresh_from_db()
        data = {"request_key":"incorrect", "action_version":version(first), "correction_reason":"误录"}
        self.post(path+"void_draft/", data, 400)
        fields = ("business_period_month","settlement_period_month","settled_at","recognized_income_amount","source_reference")
        corrected = {key:values[key] for key in fields}
        self.post(path+"revise/", {**data, **corrected, "request_key":"revision", "recognized_income_amount":"1200",
                                   "settlement_amount":"1400"})
        new = SettlementFeedback.objects.get(supersedes=first)
        path = f"{self.income}{new.pk}/"
        self.assertIn("void_draft", self.client.get(path).json()["actions"])
        data.update(action_version=version(new), request_key="withdraw")
        self.post(path+"void_draft/", data)
        self.post(path+"void_draft/", data)
        new.refresh_from_db()
        self.assertEqual((new.status_code, new.void_reason), ("VOID","误录"))
        # 业务归属在 8 月，实际结款在 9 月。区分确认收入和按结款日归集的对账金额。
        current, = self.client.get(self.income, {"current":"1","period_month":"2026-08"}).json()["results"]
        self.assertEqual((current["id"],current["recognized_income_amount"]), (first.pk,"1000.00"))
        self.assertEqual(self.summary("2026-08")["month_income"], "0.00")
        self.assertEqual(self.summary("2026-09")["month_income"], "1250.00")
        self.post(path+"confirm/", {"request_key":"late", "action_version":version(new)}, 400)
        self.post(path+"revise/", {**data, **corrected, "request_key":"again", "action_version":version(new)})
        self.assertEqual(SettlementFeedback.objects.get(supersedes=new).status_code,"DRAFT")

    def test_separate_actual_settlement_survives_income_revisions(self):
        """实际结款可以独立更正、核实为零或撤回；旧客户端省略时沿用原值。"""
        row, values = self.source(settlement_amount="1250.25")
        record = self.client.get(f"{self.income}{row.pk}/").json()
        self.assertEqual((record["settlement_amount"], record["recognized_income_amount"]), ("1250.25", "1000.00"))
        base = {key: values[key] for key in ("business_period_month", "settlement_period_month", "settled_at",
                                              "recognized_income_amount", "source_reference")}
        for index, (change, expected) in enumerate((({}, "1250.25"), ({"settlement_amount": "0"}, "0.00"),
                                                    ({"settlement_amount": None}, None))):
            self.post(f"{self.income}{row.pk}/confirm/", {"request_key": f"sign-{index}", "action_version": version(row)})
            row.refresh_from_db()
            amendment = {**base, **change, "correction_reason": "复核实际结款原单",
                         "request_key": f"amend-{index}", "action_version": version(row)}
            self.post(f"{self.income}{row.pk}/revise/", amendment)
            row = SettlementFeedback.objects.get(supersedes=row)
            detail = self.client.get(f"{self.income}{row.pk}/").json()
            self.assertEqual((detail["settlement_amount"], detail["recognized_income_amount"]), (expected, "1000.00"))

    def test_existing_revision_grant_preserves_restricted_settlement(self):
        """旧角色仍能更正获准的收入字段；附带未获准的实际结款必须拒绝。"""
        row, values = self.source(settlement_amount="725.40")
        url = f"{self.income}{row.pk}/"
        self.post(url + "confirm/", {"request_key": "sign", "action_version": version(row)})
        actor = User.objects.create_user("income_editor", PASSWORD, department=self.department, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.admin, catalog=catalog, code="income_editor", name="收入更正")
        fields = tuple(FieldRule("finance.income.field." + key, "HIDDEN", can_write=True) for key in AMEND_FIELDS)
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=(
            GrantRule("finance.income.action.view", "DEPT", fields=(FieldRule("finance.income.field.status_code", "PLAIN"),)),
            GrantRule("finance.income.action.revise", "DEPT", fields=fields),
        ))
        assign_role(actor=self.admin, catalog=catalog, role_id=role.pk, user_id=actor.pk)
        self.assertEqual(sign_in(self.client, actor.username).status_code, 200)
        original = self.client.get(url).json()
        self.assertNotIn("settlement_amount", original)
        amendment = {key: values[key] for key in AMEND_FIELDS if key in values}
        amendment.update(action_version=original["action_version"], request_key="partial-rights", correction_reason="订正结算依据")
        self.post(url + "revise/", {**amendment, "settlement_amount": "0"}, 403)
        self.post(url + "revise/", amendment)
        self.assertEqual(SettlementFeedback.objects.get(supersedes=row).settlement_amount, row.settlement_amount)

    def test_income_correction_moves_settlement_month_only_after_confirmation(self):
        original, values = self.source(settled_at="2026-08-31T23:59:59+08:00", settlement_amount="1250")
        self.assertEqual(self.summary("2026-08")["month_income"], "0.00")
        confirm = {"request_key": "confirm1", "action_version": version(original)}
        self.post(f"{self.income}{original.pk}/confirm/", confirm)
        self.post(f"{self.income}{original.pk}/confirm/", confirm)
        self.assertEqual(self.summary("2026-08")["month_income"], "1250.00")
        original.refresh_from_db()
        corrected = {k: v for k, v in values.items() if k not in ("project_id", "settlement_no")}
        corrected.update(business_period_month="2026-09-01", recognized_income_amount="990.00", request_key="income-amend",
                         settled_at="2026-09-01T00:00:00+08:00", settlement_amount="1200",
                         correction_reason="双方复核实际结款日期和最终金额", action_version=version(original))
        self.post(f"{self.income}{original.pk}/revise/", corrected)
        self.post(f"{self.income}{original.pk}/revise/", corrected)
        revision = SettlementFeedback.objects.get(supersedes=original)
        self.assertEqual(self.summary("2026-08")["month_income"], "1250.00")
        self.post(f"{self.income}{revision.pk}/confirm/", {"request_key":"confirm2", "action_version":version(revision)})
        self.assertEqual(self.summary("2026-08")["month_income"], "0.00")
        self.assertEqual(self.summary("2026-09")["month_income"], "1200.00")
        old = self.client.get(self.income, {"period_month":"2026-08"}).json()["results"]
        self.assertEqual([r["recognized_income_amount"] for r in old], ["1000.00"])
        current = self.client.get(self.income, {"current":"1"}).json()["results"]
        self.assertEqual([r["id"] for r in current], [revision.pk])

    def test_invoice_cash_and_ar_movements_use_their_own_dates(self):
        settlement, _ = self.source(settlement_amount="1250")
        self.post(f"{self.income}{settlement.pk}/confirm/", {"request_key":"sign", "action_version":version(settlement)})
        project = self.projects[0]
        ar_body = {**test_workbench.FinanceWorkbenchTests.ar_body(self, project), "settlement_feedback_id": settlement.pk}
        self.post(self.url, {**ar_body, "project_id": self.projects[1].pk}, 403)
        self.post(self.url, ar_body)
        receivable = Receivable.objects.get()
        self.assertEqual(self.client.get(f"{self.url}{receivable.pk}/").json()["settlement_feedback_id"], settlement.pk)
        self.post(f"{self.url}{receivable.pk}/confirm/", {})
        invoice_url = "/api/finance/invoices/"
        self.post(invoice_url, {"project_id":project.pk,"business_period_month":"2026-08-01","settlement_period_month":"2026-09-01",
                  "issued_on":"2026-09-02","subject_code":"A","issuer_name":"样例","invoice_type":"电子普票","invoice_no":"INV-8",
                  "gross_amount":"1000","source_record_key":"voucher-eight","request_key":"invoice-eight"})
        invoice = Invoice.objects.get()
        self.post(f"{invoice_url}{invoice.pk}/confirm/", {"request_key":"sign-invoice","action_version":invoice.action_version})
        cash_url = "/api/finance/receipts/"
        for index, (on, amount) in enumerate((("2026-08-30", "300"), ("2026-09-05", "500"))):
            self.post(cash_url, {"project_id":project.pk,"financial_record_key":f"C{index}","occurred_at":on+"T15:00:00+08:00",
                      "business_period_month":"2026-08-01","settlement_period_month":"2026-09-01","collection_amount":amount,
                      "request_key":f"cash{index}"})
            receipt = SettlementFeedback.objects.get(financial_record_key=f"C{index}")
            self.post(f"{cash_url}{receipt.pk}/confirm/", {})
            self.post(f"{self.url}{receivable.pk}/allocate/", {"receipt_id":receipt.pk,"amount":amount,"effective_on":on,
                      "request_key":f"apply{index}"})
        self.assertEqual(self.summary("2026-09")["closing_balance"],"200.00")
        move = ReceivableAllocation.objects.filter(kind="ALLOCATE").last()
        self.post(f"{self.url}{receivable.pk}/reverse/", {"allocation_id":move.pk,"amount":"100","effective_on":"2026-09-06",
                  "request_key":"reverse-one"})
        fields = ("month_income","month_invoiced","month_cash","month_applied","closing_balance")
        august, september = self.summary("2026-08"), self.summary("2026-09")
        self.assertEqual([august[k] for k in fields], ["0.00","0.00","300.00","300.00","700.00"])
        self.assertEqual([september[k] for k in fields], ["1250.00","1000.00","500.00","400.00","300.00"])

    def test_reconciliation_requires_both_source_amount_and_report_scope(self):
        catalog = get_catalog()
        staff = User.objects.create_user("recon_reader", PASSWORD, department=self.department, must_change_password=False)
        role = create_role(actor=self.admin,catalog=catalog,code="recon",name="部门月度对账")
        assign_role(actor=self.admin,catalog=catalog,role_id=role.pk,user_id=staff.pk)
        menus = ("finance.reconciliation.menu.list",)
        grants = (GrantRule("finance.reconciliation.action.view","DEPT",fields=(
            FieldRule("finance.reconciliation.field.month_income","PLAIN"),)), GrantRule("finance.income.action.view","DEPT",fields=(
            FieldRule("finance.income.field.recognized_income_amount","MASKED"),)))
        replace_authorizations(actor=self.admin,catalog=catalog,role_id=role.pk,menus=menus,grants=grants)
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client,staff.username).status_code,200)
        rows = client.get(self.report).json()
        self.assertEqual(rows["count"],1)
        self.assertNotIn("month_income",rows["results"][0])
        self.assertEqual(client.get(f"{self.report}{self.projects[1].pk}/").status_code,403)
        self.assertEqual(client.get(self.income, {"period_month":"2026-08"}).status_code,403)
        replace_authorizations(actor=self.admin,catalog=catalog,role_id=role.pk,menus=menus,grants=())
        self.assertEqual(client.get(self.report).status_code,403)
