"""FIN-02 正式入口验证业务月、原始凭据、应收月末回放和独立字段范围。"""
from datetime import date, datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import Receivable
from apps.finance.services.maintenance import version
from apps.finance.services.receivables import allocate_receivable, reverse_receivable
from apps.finance.tests import test_workbench
from apps.finance.tests.test_receivables import ReceivableFixtures
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import MonthlyMetric, Project, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProjectIncomeLedgerTests(TestCase):
    report = "/api/finance/project-income/"
    income = "/api/finance/income/"

    def setUp(self):
        test_workbench.FinanceWorkbenchTests.setUp(self)
        # 固定查询时的办理日，使历史余额、未来占用及当前可执行的入口可重复验证。
        self.enterContext(patch("apps.finance.project_income_workbench.localdate", return_value=date(2026,11,24)))
        self.p = self.projects[0]
        for project in self.projects:
            self.add_version(project, project.department, 8, 1)

    def add_version(self, project, department, month, revision):
        start = timezone.make_aware(datetime(2026, month, 1))
        return ProjectVersion.objects.create(project=project, department=department, revision_no=revision,
            department_name_snapshot=department.name, project_name_snapshot=project.name,
            effective_from_at=start, recorded_at=start, project_status_code=project.status_code)

    def post(self, url, data):
        response = submit(self.client, url, data)
        self.assertEqual(response.status_code, 204, response.content)

    def detail(self, month="2026-08", **query):
        response = self.client.get(f"{self.report}{self.p.pk}/", {"period_month": month, **query})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def settlement(self, number="SET8", **fields):
        month = fields.get("business_period_month", "2026-08-01")[:7]
        self.post(self.income, {"project_id": self.p.pk, "settlement_no": number, "business_period_month": "2026-08-01",
            "settlement_period_month": "2026-09-01", "settled_at": month+"-02T10:00:00+08:00",
            "settlement_amount": fields.get("recognized_income_amount", "1000.00"),
            "recognized_income_amount": "1000.00", "source_reference": "已签结算单", "request_key": "new"+number, **fields})
        row = SettlementFeedback.objects.get(financial_record_key=number)
        self.post(f"{self.income}{row.pk}/confirm/", {"request_key": "confirm"+number, "action_version": version(row)})
        return row

    def debt(self, number, settlement=None, **fields):
        data = {"request_key": number, "receivable_no": number, "project_id": self.p.pk, "amount": "1000",
                "due_on": "2026-08-31", "recognized_on": "2026-08-10", "source_record_key": "SOURCE"+number, **fields}
        if settlement is not None:
            data["settlement_feedback_id"] = settlement.pk
        self.post(self.url, data)
        debt = Receivable.objects.get(receivable_no=number)
        self.post(f"{self.url}{debt.pk}/confirm/", {})
        return debt

    def ledger_page(self, month="2026-08", **query):
        response = self.client.get(self.report, {"period_month": month, **query})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def filter_reader(self, name, report_fields, project_fields):
        """按当前部门独立赋予台账与来源字段，覆盖筛选所需的两个授权入口。"""
        report = "finance.project_income"
        viewer = create_operator(admin=self.admin, catalog=get_catalog(), username=name, password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), rights={report:"view", "pm.project":"view"},
            menus={report}, read_fields={report:{"period_month", *report_fields}, "pm.project":set(project_fields)})
        self.assertEqual(sign_in(self.client, viewer.username).status_code, 200)

    def test_invoice_basis_follows_business_month_and_contract_segments(self):
        from apps.pm.services.project_lifecycle import revise_project_terms
        self.settlement()
        later = date(2026,8,17)
        revise_project_terms(project_id=self.p.pk, effective_on=date(2026,8,4), terms_reference="合成收费 A",
                             base_service_fee="0", commission_kind_code="RATE", commission_rate="0.05123456")
        revise_project_terms(project_id=self.p.pk, effective_on=later, terms_reference="合成收费 B",
                             base_service_fee="460.50", commission_kind_code="AMOUNT", commission_amount="25.00")
        url = f"{self.report}{self.p.pk}/invoice-basis/"
        query = {"period_month":"2026-08"}
        for invalid in ({}, {**query,"end_month":"2026-09"}, {**query,"as_of":"2026-09-01"}):
            self.assertEqual(self.client.get(url,invalid).status_code,400)
        response = self.client.get(url,query)
        self.assertEqual(response.status_code,200,response.content)
        self.assertIn("no-store",response["Cache-Control"])
        data = response.json()
        self.assertEqual(data["payment_as_of"], "2026-08-31")
        self.assertEqual(data["amounts_and_status"]["recognized_income"], "1000.00")
        self.assertIsNone(data["amounts_and_status"]["actual_gsv"])
        parts = data["contract_segments"]
        self.assertEqual([r["ends_on"] for r in parts],["2026-08-03","2026-08-16","2026-08-31"])
        self.assertEqual(parts[0]["coverage_issue"],"MISSING_TERMS")
        self.assertEqual((parts[1]["base_service_fee"],parts[1]["commission_percent"]),("0.00","5.123456"))
        self.assertEqual((parts[2]["base_service_fee"],parts[2]["commission_percent"]),("460.50",None))
        self.assertIsNone(self.client.get(url,{"period_month":"2026-09"}).json()["amounts_and_status"]["recognized_income"])

    def test_invoice_keeps_selected_settlement_while_project_basis_follows_new_confirmations(self):
        from apps.finance.invoice_models import Invoice
        original = self.settlement(settlement_amount="1200")
        original.refresh_from_db()
        invoices = "/api/finance/invoices/"
        self.post(invoices,dict(project_id=self.p.pk, settlement_feedback_id=original.pk, request_key="basis-invoice",
            business_period_month="2026-08-01", settlement_period_month="2026-09-01", issued_on="2026-09-18",
            source_record_key="INV-081", invoice_no="INV-081", gross_amount="1200.00", subject_code="SELLER",
            issuer_name="测试公司", invoice_type="电子普票"))
        invoice_url = f"{invoices}{Invoice.objects.get().pk}/"
        self.post(invoice_url+"confirm/",dict(request_key="basis-sign",action_version=self.client.get(invoice_url).json()["action_version"]))
        basis_url = f"{self.report}{self.p.pk}/invoice-basis/"
        def income():
            return self.client.get(basis_url,{"period_month":"2026-08"}).json()["amounts_and_status"]["recognized_income"]
        self.post(f"{self.income}{original.pk}/revise/",dict(request_key="basis-revise", action_version=version(original),
            business_period_month="2026-08-01", settlement_period_month="2026-09-01", settled_at="2026-09-02T10:00:00+08:00",
            recognized_income_amount="1010.00", settlement_amount="1210.00", source_reference="结算更正单",
            correction_reason="品牌补记十元"))
        revised = SettlementFeedback.objects.get(supersedes=original)
        self.assertEqual(income(),"1000.00")
        self.post(f"{self.income}{revised.pk}/confirm/",dict(request_key="basis-reconfirm",action_version=version(revised)))
        self.assertEqual(income(),"1010.00")
        saved = self.client.get(invoice_url).json()
        self.assertEqual((saved["settlement_feedback_id"],saved["settlement_revision_no"],saved["suggested_gross_amount"]),
                         (original.pk,1,"1200.00"))

    def test_invoice_basis_separates_historical_scope_source_fields_and_evidence(self):
        from apps.pm.services.project_lifecycle import revise_project_terms
        revise_project_terms(project_id=self.p.pk, effective_on=self.p.starts_on, terms_reference="受限",
                             base_service_fee="567.89", commission_kind_code="RATE", commission_rate="0.08")
        url = f"{self.report}{self.p.pk}/invoice-basis/"
        query = {"period_month":"2026-08"}
        fields = {"project_code","starts_on","ends_on","effective_on","base_service_fee"}
        self.filter_reader("basis_no_evidence",{"project_code"},fields)
        data = self.client.get(url,query).json()
        self.assertEqual(data["amounts_and_status"],{"project_code":self.p.project_code})
        self.assertNotIn("contract_segments",data)
        self.filter_reader("basis_partial",{"evidence","project_code"},fields)
        data = self.client.get(url,query).json()
        self.assertEqual(data["contract_segments"],[{"starts_on":"2026-08-01","ends_on":"2026-08-31",
                          "coverage_issue":None,"base_service_fee":"567.89"}])
        self.assertEqual(self.client.get(f"{self.report}{self.projects[1].pk}/invoice-basis/",query).status_code,403)
        Project.objects.filter(pk=self.p.pk).update(department=self.other)
        self.assertNotIn("contract_segments",self.client.get(url,query).json())

    def test_manager_penalty_requires_original_fields_and_does_not_reduce_settlement_twice(self):
        self.settlement()
        self.p.penalty_reports.create(project_version=self.p.versions.get(), period_month=date(2026,8,1),
            revision_no=1, project_penalty="500", source_reference="原单扣罚依据", baseline="0",
            submitted_by=self.admin, request_key="manager-penalty")
        detail = self.detail()
        self.assertEqual((detail["recognized_income"], detail["penalty_amount"]), ("1000.00","500.00"))
        self.assertIn("部门经理项目扣罚", str(detail["sections"]))
        self.filter_reader("penalty_amount_only", {"penalty_amount","evidence"}, {"penalty_month","project_penalty"})
        limited = self.detail()
        self.assertEqual(limited["penalty_amount"], "500.00")
        self.assertNotIn("原单扣罚依据", str(limited))
        self.filter_reader("penalty_hidden", {"penalty_amount","evidence"}, {"name"})
        hidden = self.detail()
        self.assertNotIn("penalty_amount", hidden)
        self.assertNotIn("部门经理项目扣罚", str(hidden.get("sections")))

    def test_calendar_budget_amounts_require_new_source_fields(self):
        from apps.pm.services.project_lifecycle import confirm_monthly_target, record_monthly_target
        budget = record_monthly_target(project_id=self.p.pk, period_month=date(2026,8,1), request_key="formal-budget",
            split_by_calendar=True, target_gsv="100",target_settlement="10",target_roi="2")
        confirm_monthly_target(budget.pk)
        self.assertEqual(self.detail()["planned_settlement"], "10.00")
        self.filter_reader("opening_only", {"planned_gsv","planned_settlement","evidence"},
                           {"name","target_month","target_gsv","target_settlement"})
        self.assertNotIn("planned_settlement",self.detail())
        resource = "pm.monthly_target"
        viewer = create_operator(admin=self.admin,catalog=get_catalog(),username="budget_gsv_fin",password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,),
            rights={"finance.project_income":"view",resource:"view"},menus={"finance.project_income"},
            read_fields={"finance.project_income":{"planned_gsv","planned_settlement","evidence","period_month"},
                         resource:{"project_id","period_month","is_effective","target_gsv"}})
        self.assertEqual(sign_in(self.client,viewer.username).status_code,200)
        detail = self.detail()
        self.assertEqual(detail["planned_gsv"],"100.000000")
        self.assertNotIn("planned_settlement",detail)
        for section in detail.get("sections", []):
            for item in section["rows"]:
                if item.get("source_type") == "项目月度目标":
                    self.assertNotIn("revision_no",item)
                    self.assertNotIn("planned_settlement",item)

    def test_name_and_department_filters_intersect_before_pagination(self):
        """跨部门存在同名项目。先筛选再分页，两页均可取回命中项目。"""
        self.projects[1].versions.update(project_name_snapshot="同名 Aster 店")
        matches = []
        for seq in (3, 4):
            project = Project.objects.create(client=self.p.client, department=self.department,
                project_code=f"F01-{seq}", code_month=self.p.code_month, sequence_no=seq,
                name=f"Aster 直播间 {seq}", starts_on=self.p.starts_on,
                create_request_key=f"f01-project-{seq}", create_request_fingerprint="c"*64)
            self.add_version(project, self.department, 8, 1)
            matches.append(project.pk)
        ordinary = self.ledger_page()
        self.assertEqual(ordinary["count"], 4)
        self.assertTrue(ordinary["filter_options"]["project_name"])
        self.assertCountEqual(ordinary["filter_options"]["departments"],
            [{"id": dept.pk, "name": dept.name} for dept in (self.department, self.other)])
        self.assertEqual(self.ledger_page(project_name="ster")["count"], 3)
        self.assertEqual(self.ledger_page(department_id=self.department.pk)["count"], 3)
        query = {"department_id": self.department.pk, "project_name": "  stER  ", "page_size": 1}
        for page, pk in enumerate(matches, 1):
            result = self.ledger_page(page=page, **query)
            self.assertEqual(result["count"], 2)
            self.assertEqual([row["id"] for row in result["results"]], [pk])
            self.assertEqual(result["filter_options"], ordinary["filter_options"])

    def test_filters_follow_month_end_names_and_departments(self):
        """九月转部并更名，八月名称与归属仍取八月快照，详情保留原月份。"""
        self.p.versions.update(project_name_snapshot="八月选品", department_name_snapshot="八月业务部")
        self.p.name = "九月选品"
        self.p.department = self.other
        self.p.save(update_fields=["name", "department"])
        self.add_version(self.p, self.other, 9, 2)
        old = {"project_name":"八月", "department_id":self.department.pk}
        new = {"project_name":"九月", "department_id":self.other.pk}
        august = self.ledger_page(**old)
        self.assertEqual([row["id"] for row in august["results"]], [self.p.pk])
        self.assertIn({"id":self.department.pk, "name":"八月业务部"}, august["filter_options"]["departments"])
        self.assertEqual(self.detail()["project_name"], "八月选品")
        self.assertEqual(self.ledger_page(**new)["count"], 0)
        self.assertEqual(self.ledger_page("2026-09", **old)["count"], 0)
        september = self.ledger_page("2026-09", **new)
        self.assertEqual([row["id"] for row in september["results"]], [self.p.pk])
        self.assertEqual(september["filter_options"]["departments"], [{"id":self.other.pk, "name":self.other.name}])

    def test_filters_and_options_respect_source_department_after_transfer(self):
        self.filter_reader("filter_transfer", {"project_name", "department_name"}, {"name", "department_id"})
        home = {"id":self.department.pk, "name":self.department.name}
        self.assertEqual(self.ledger_page()["filter_options"]["departments"], [home])
        foreign = self.ledger_page(department_id=self.other.pk)
        unknown = self.ledger_page(department_id=999999)
        for result in (foreign, unknown):
            self.assertEqual(result["count"], 0)
            self.assertEqual(result["results"], [])
            self.assertEqual(result["filter_options"]["departments"], [home])
        self.p.department = self.other
        self.p.save(update_fields=["department"])
        self.add_version(self.p, self.other, 9, 2)
        # 历史月份可见本部门项目行，但失去当前项目来源权限后，两种条件都不能命中该行。
        historic = self.ledger_page()
        self.assertEqual(historic["count"], 1)
        self.assertNotIn("project_name", historic["results"][0])
        self.assertEqual(historic["filter_options"]["departments"], [])
        self.assertEqual(self.ledger_page(project_name=self.p.name)["count"], 0)
        self.assertEqual(self.ledger_page(department_id=self.department.pk)["count"], 0)

    def test_hidden_report_or_source_fields_cannot_be_queried(self):
        # 第一岗只能读部门，第二岗只能读项目名；另一资源即使有明文也不补足隐藏字段。
        for user, report_fields, source_fields, denied_key, denied_value in (
            ("hide_report_name", {"department_name"}, {"department_id", "name"}, "project_name", self.p.name),
            ("hide_source_department", {"project_name", "department_name"}, {"name"}, "department_id", self.department.pk),
        ):
            with self.subTest(user=user):
                self.filter_reader(user, report_fields, source_fields)
                choices = self.ledger_page()["filter_options"]
                self.assertEqual(choices["project_name"], denied_key != "project_name")
                self.assertEqual(bool(choices["departments"]), denied_key != "department_id")
                response = self.client.get(self.report, {"period_month":"2026-08", denied_key:denied_value})
                self.assertEqual(response.status_code, 403)

    def test_filter_query_shape_is_validated_on_list_and_detail(self):
        for values in ({"department_id":0}, {"department_id":"01"}, {"department_id":str(2**63)},
                       {"project_name":" "}, {"project_name":"x"*129}, {"project_name":["one", "two"]}):
            with self.subTest(values=values):
                self.assertEqual(self.client.get(self.report, {"period_month":"2026-08", **values}).status_code, 400)
        for values in ({"project_name":"项目"}, {"department_id":self.department.pk}):
            with self.subTest(values=values):
                response = self.client.get(f"{self.report}{self.p.pk}/", {"period_month":"2026-08", **values})
                self.assertEqual(response.status_code, 400)

    def test_range_paginates_project_month_rows_in_month_then_project_order(self):
        """一页可同时包含两个业务月；同一项目的每个月份各占一行。"""
        expected = [(month, project.pk) for month in ("2026-08-01", "2026-09-01") for project in self.projects]
        actual = []
        for page in (1, 2):
            result = self.ledger_page(end_month="2026-09", page_size=3, page=page)
            self.assertEqual(result["count"], 4)
            self.assertEqual(len(result["results"]), 3 if page == 1 else 1)
            actual.extend((row["period_month"], row["id"]) for row in result["results"])
        self.assertEqual(actual, expected)
        single = self.ledger_page()
        self.assertEqual(single["max_range_months"], 24)
        same_month = self.ledger_page(end_month="2026-08")
        for key in ("count", "results", "filter_options"):
            self.assertEqual(same_month[key], single[key])

    def test_range_month_end_and_explicit_cutoff_trace_each_row_to_its_debt(self):
        """八月的应收九月收到钱，九月另有应收；统一截止日仅改变八月的回款。"""
        august = self.debt("RANGE-AR8", self.settlement("RANGE-SET8"))
        september = self.debt("RANGE-AR9", self.settlement("RANGE-SET9",
            business_period_month="2026-09-01", recognized_income_amount="400"), amount="400",
            recognized_on="2026-09-02", due_on="2026-09-30")
        cash = ReceivableFixtures().cash(self.p, "RANGE-BANK", date(2026, 9, 10), "250")
        allocate_receivable(august.pk, request_key="range-pay-august", receipt_id=cash.pk,
                            effective_on=date(2026, 9, 10), amount="250")
        for cutoff, expected_august in (({}, ("0.00", "1000.00", "2026-08-31")),
                                        ({"as_of": "2026-09-30"}, ("250.00", "750.00", "2026-09-30"))):
            with self.subTest(cutoff=cutoff):
                result = self.ledger_page(end_month="2026-09", department_id=self.department.pk, **cutoff)
                self.assertEqual(result["count"], 2)
                expected = [(august, "2026-08", "1000.00", expected_august),
                            (september, "2026-09", "400.00", ("0.00", "400.00", "2026-09-30"))]
                for row, (debt, month, income, (received, balance, day)) in zip(result["results"], expected, strict=True):
                    self.assertEqual((row["id"], row["period_month"], row["recognized_income"]),
                                     (self.p.pk, month+"-01", income))
                    self.assertEqual((row["received_amount"], row["remaining_amount"]), (received, balance))
                    detail = self.detail(month, **cutoff)
                    source, = [r for section in detail["sections"] for r in section["rows"]
                               if r.get("source_resource") == "finance.receivable"]
                    self.assertEqual((source["source_id"], source["as_of"]), (debt.pk, day))
                    original = self.client.get(f"{self.url}{source['source_id']}/", {"as_of": source["as_of"]})
                    self.assertEqual(original.status_code, 200)
                    self.assertEqual(original.json()["balance"], balance)

    def test_range_filters_use_each_months_department_and_current_source_access(self):
        """名称、部门及可见项目按同一个月求交，不能把八月名称和九月归属拼成一行。"""
        self.p.versions.update(project_name_snapshot="八月选品", department_name_snapshot="八月业务部")
        # 第二个部门同一编号在八九月有不同名称，候选按编号只保留区间内较新的名称。
        self.projects[1].versions.update(department_name_snapshot="八月协作部")
        self.p.name = "九月选品"
        self.p.department = self.other
        self.p.save(update_fields=["name", "department"])
        self.add_version(self.p, self.other, 9, 2)
        for name, dept, months in (("八月", self.department, ["2026-08-01"]), ("八月", self.other, []),
                                   ("九月", self.other, ["2026-09-01"]), ("九月", self.department, [])):
            with self.subTest(name=name, dept=dept.pk):
                result = self.ledger_page(end_month="2026-09", department_id=dept.pk, project_name=name)
                self.assertEqual([(row["period_month"], row["id"]) for row in result["results"]],
                                 [(month, self.p.pk) for month in months])
                self.assertCountEqual(result["filter_options"]["departments"],
                    [{"id":self.department.pk, "name":"八月业务部"}, {"id":self.other.pk, "name":self.other.name}])
        self.filter_reader("range_transfer", {"project_name", "department_name"}, {"name", "department_id"})
        historic = self.ledger_page(end_month="2026-09")
        self.assertEqual(historic["count"], 1)
        self.assertEqual(historic["results"][0]["period_month"], "2026-08-01")
        self.assertNotIn("project_name", historic["results"][0])
        self.assertEqual(historic["filter_options"]["departments"], [])
        self.assertEqual(self.ledger_page(end_month="2026-09", project_name="选品")["count"], 0)

    def test_range_boundaries_and_detail_validation(self):
        """跨年最多 24 个月。起止月份重复、缺失、倒置或附在单月明细请求时拒绝。"""
        longest = self.ledger_page("2024-10", end_month="2026-09", department_id=self.department.pk)
        self.assertEqual(longest["count"], 2)
        self.assertEqual([r["period_month"] for r in longest["results"]], ["2026-08-01", "2026-09-01"])
        invalid = ({"end_month":"2026-09"}, {"period_month":"2026-08", "end_month":""},
                   {"period_month":"2026-09", "end_month":"2026-08"}, {"period_month":"2024-09", "end_month":"2026-09"},
                   {"period_month":"2026-08", "end_month":["2026-08", "2026-09"]},
                   {"period_month":["2026-08", "2026-09"], "end_month":"2026-09"},
                   {"period_month":"2026-08", "end_month":"2026-13"},
                   {"period_month":"9999-11", "end_month":"9999-12"})
        for params in invalid:
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.report, params).status_code, 400)
        self.assertEqual(self.client.get(f"{self.report}{self.p.pk}/",
            {"period_month":"2026-08", "end_month":"2026-09"}).status_code, 400)
        # 未授权月份字段的岗位仍可打开缺省台账，月范围能力隐藏，不能通过区间推断月份。
        report = "finance.project_income"
        reader = create_operator(admin=self.admin, catalog=get_catalog(), username="range_hidden_month",
            password=PASSWORD, department=self.department, department_ids=(self.department.pk,), menus={report},
            rights={report:"view"}, read_fields={report:{"project_code"}})
        self.assertEqual(sign_in(self.client, reader.username).status_code, 200)
        default = self.client.get(self.report)
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["max_range_months"], 0)
        self.assertEqual(self.client.get(self.report, {"period_month":"2026-08", "end_month":"2026-09"}).status_code, 403)

    def test_split_receipt_tracks_each_debt_at_selected_date_and_preserves_month_end(self):
        """一笔九月到账分核两张跨月应收，每个业务月沿原单返回累计净核销。"""
        august = self.debt("AR-AUG", self.settlement("SET-AUG"), amount="20000")
        september = self.debt("AR-SEP", self.settlement("SET-SEP", business_period_month="2026-09-01",
            recognized_income_amount="99000"), amount="100000", recognized_on="2026-09-01", due_on="2026-09-30")
        receipt = ReceivableFixtures().cash(self.p, "CASH-50000", date(2026,9,2), "50000")
        # 已到账待核销时，应收的已收仍为零，与“没有已确认的关联应收”分别显示。
        before = self.detail("2026-09", as_of="2026-09-02")
        self.assertEqual((before["received_amount"], before["remaining_amount"]), ("0.00", "100000.00"))
        self.assertIsNone(self.detail("2026-09", as_of="2026-08-31")["received_amount"])
        for debt, amount in ((august, "20000"), (september, "30000")):
            allocate_receivable(debt.pk, request_key=debt.receivable_no+"-allocate", receipt_id=receipt.pk,
                                effective_on=date(2026,9,3), amount=amount)
        for month, debt, paid, balance, income in (
            ("2026-08", august, "20000.00", "0.00", "1000.00"),
            ("2026-09", september, "30000.00", "70000.00", "99000.00"),
        ):
            query = {"period_month": month, "as_of": "2026-09-03"}
            listing = self.client.get(self.report, query).json()["results"]
            entry = next(row for row in listing if row["id"] == self.p.pk)
            detail = self.detail(month, as_of=query["as_of"])
            for row in (entry, detail):
                self.assertEqual((row["received_amount"], row["remaining_amount"], row["recognized_income"]),
                                 (paid, balance, income))
                self.assertEqual(row.get("can_allocate", False), debt == september)
            lines = [r for section in detail["sections"] for r in section["rows"]]
            source, = [r for r in lines if r["source_type"] == "正式应收"]
            self.assertEqual((source["source_id"], source["as_of"], source["received_amount"], source["remaining_amount"]),
                             (debt.pk, query["as_of"], paid, balance))
            self.assertEqual(source.get("can_allocate", False), debt == september)
            original = self.client.get(f"{self.url}{debt.pk}/", {"as_of": source["as_of"]}).json()
            self.assertEqual(original["balance"], balance)
            cash, = [r for r in lines if r.get("source_resource") == "finance.receipt"]
            cash_original = self.client.get(f"/api/finance/receipts/{cash['source_id']}/").json()
            self.assertEqual(cash_original["collection_amount"], "50000.00")
        # 九月底的部分冲回只影响九月应收在冲回生效后的余额。
        reverse_receivable(september.pk, request_key="reverse-5000", allocation_id=september.movements.get().pk,
                           effective_on=date(2026,9,29), amount="5000")
        september_end = self.detail("2026-09")
        self.assertEqual((september_end["received_amount"], september_end["remaining_amount"]), ("25000.00", "75000.00"))
        self.assertEqual(self.detail("2026-09", as_of="2026-09-28")["received_amount"], "30000.00")
        august_end = self.detail()
        self.assertEqual((august_end["received_amount"], august_end["remaining_amount"]), ("0.00", "20000.00"))
        self.assertNotIn("can_allocate", august_end)
        self.assertFalse(any("can_allocate" in r for section in august_end["sections"] for r in section["rows"]))

    def test_receipt_fully_assigned_to_one_debt_and_only_open_detail_has_action(self):
        settlement = self.settlement()
        debt = self.debt("AR-OPEN", settlement, amount="100000")
        closed = self.debt("AR-CLOSED", settlement)
        for target, amount in ((debt, "50000"), (closed, "1000")):
            cash = ReceivableFixtures().cash(self.p, "CASH-"+target.receivable_no, date(2026,8,15), amount)
            allocate_receivable(target.pk, request_key="USE-"+target.receivable_no, receipt_id=cash.pk,
                                effective_on=date(2026,8,15), amount=amount)
        result = self.detail()
        self.assertEqual((result["received_amount"], result["remaining_amount"]), ("51000.00", "50000.00"))
        sources = {r["source_id"]:r for section in result["sections"] for r in section["rows"]
                   if r["source_type"] == "正式应收"}
        self.assertEqual((sources[debt.pk]["received_amount"], sources[debt.pk]["remaining_amount"]), ("50000.00", "50000.00"))
        self.assertTrue(sources[debt.pk]["can_allocate"])
        self.assertNotIn("can_allocate", sources[closed.pk])
        # 已登记十二月的全额核销，今天不能再占用这 5 万元。八月底的余额仍照常回看。
        next_cash = ReceivableFixtures().cash(self.p, "FUTURE-CASH", date(2026,12,1), "50000")
        allocate_receivable(debt.pk, request_key="FUTURE-FULL", receipt_id=next_cash.pk,
                            effective_on=date(2026,12,1), amount="50000")
        snapshot = self.detail()
        self.assertEqual(snapshot["remaining_amount"], "50000.00")
        self.assertNotIn("can_allocate", snapshot)

    def test_collection_date_validation_and_action_visibility(self):
        self.debt("AR", self.settlement())
        for endpoint in (self.report, f"{self.report}{self.p.pk}/"):
            for suffix in ("2026-02-30", "20260905", "2026-09-02&as_of=2026-08-31"):
                self.assertEqual(self.client.get(endpoint+"?period_month=2026-08&as_of="+suffix).status_code, 400)
        for name, ar_actions, visible in (
            ("read_only", "view", {"period_month","received_amount","remaining_amount","evidence"}),
            ("no_balance", "view allocate", {"period_month","received_amount","evidence"}),
            ("no_evidence", "view allocate", {"period_month","received_amount","remaining_amount"}),
        ):
            viewer = create_operator(admin=self.admin, catalog=get_catalog(), username="fin07_"+name, password=PASSWORD,
                department=self.department, department_ids=(self.department.pk,), menus={"finance.project_income"},
                rights={"finance.project_income":"view","finance.income":"view","finance.receivable":ar_actions},
                read_fields={"finance.project_income": visible})
            sign_in(self.client, viewer.username)
            detail = self.detail(as_of="2026-09-03")
            self.assertNotIn("can_allocate", detail)
            self.assertFalse(any("can_allocate" in row for section in detail.get("sections", []) for row in section["rows"]))

    def test_one_row_per_project_with_distinct_business_income_and_month_end_debt(self):
        settlement = self.settlement(settlement_amount="800.00")
        debt = self.debt("AR8", settlement)
        self.debt("UNLINKED")
        url = "/api/finance/receipts/"
        for index, (day, amount) in enumerate((("2026-08-20", "300"), ("2026-09-02", "500"))):
            key = f"CASH{index}"
            self.post(url, {"project_id": self.p.pk, "financial_record_key": key, "occurred_at": day+"T10:00:00+08:00",
                "business_period_month": "2026-08-01", "settlement_period_month": "2026-09-01", "collection_amount": amount,
                "request_key": key})
            receipt = SettlementFeedback.objects.get(financial_record_key=key)
            self.post(f"{url}{receipt.pk}/confirm/", {})
            self.post(f"{self.url}{debt.pk}/allocate/", {"receipt_id": receipt.pk, "amount": amount,
                      "effective_on": day, "request_key": "A"+key})
        listing = self.client.get(self.report, {"period_month": "2026-08", "page_size": 1}).json()
        self.assertEqual(listing["count"], 2)
        row, = listing["results"]
        self.assertEqual((row["actual_settlement"], row["recognized_income"]), ("800.00", "800.00"))
        self.assertEqual((row["received_amount"], row["remaining_amount"], row["payment_status"]),
                         ("300.00", "700.00", "部分核销"))
        self.assertNotIn("sections", row)
        evidence = [r for section in self.detail()["sections"] for r in section["rows"]]
        self.assertTrue(any(r.get("document_no") == "SET8" and r["revision_no"] == 1 for r in evidence))
        self.assertTrue(any(r.get("document_no") == "AR8" and r["source_id"] == debt.pk for r in evidence))
        self.assertFalse(any(r.get("document_no") == "UNLINKED" for r in evidence))
        self.assertEqual([r["amount"] for r in evidence if r["source_type"] == "核销"], ["300.00"])
        self.assertEqual([r["document_no"] for r in evidence if r["source_type"] == "核销"], ["CASH0"])
        self.assertIsNone(self.detail("2026-09")["remaining_amount"])
        first = debt.movements.order_by("effective_on").first()
        refund = record_settlement_feedback(project_id=self.p.pk, feedback_key="RF8", feedback_kind_code="REFUND",
            financial_record_key="RF8", related_financial_record_key="CASH0", source_record_key="RF8", source_version_key="1",
            business_period_month=date(2026, 8, 1), settlement_period_month=date(2026, 8, 1), collection_amount="-100",
            occurred_at=timezone.make_aware(datetime(2026, 8, 25)))
        confirm_settlement_feedback(refund.pk)
        self.post(f"{self.url}{debt.pk}/reverse/", {"allocation_id": first.pk, "amount":"100",
                                                    "effective_on":"2026-08-25", "refund_id":refund.pk, "request_key":"undo100"})
        amended = self.detail()
        self.assertEqual((amended["received_amount"], amended["remaining_amount"]), ("200.00", "800.00"))
        reverse, = [r for s in amended["sections"] for r in s["rows"] if r["source_type"] == "核销冲回"]
        self.assertEqual(reverse["allocation_id"], first.pk)
        self.assertEqual(reverse["refund_id"], refund.pk)
        self.assertNotIn("source_resource", reverse)
        documents = {r["source_resource"]: r for s in amended["sections"] for r in s["rows"] if "source_resource" in r}
        self.assertEqual(documents["finance.income"]["source_id"], settlement.pk)
        self.assertEqual(documents["finance.receipt"]["source_id"], first.receipt_id)
        self.assertEqual(documents["finance.receivable"]["as_of"], "2026-08-31")
        original = self.client.get(f"{self.url}{debt.pk}/", {"as_of": documents["finance.receivable"]["as_of"]})
        self.assertEqual(original.json()["balance"], amended["remaining_amount"])
        # 只获应收与核销明细权限时，不能用到账单号或关联编号反查独立的回款原单。
        reader = create_operator(admin=self.admin, catalog=get_catalog(), username="ledger_ar_reader", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), menus={"finance.project_income"},
            rights={"finance.project_income":"view", "finance.income":"view", "finance.receivable":"view"},
            read_fields={"finance.project_income":{"period_month","received_amount","evidence"},
                         "finance.income":{"business_period_month","status_code"},
                         "finance.receivable":{"settlement_feedback_id","status_code","recognized_on","movements","kind",
                                               "effective_on","amount","receipt_id","allocation_id"}})
        sign_in(self.client, reader.username)
        permitted = [r for s in self.detail()["sections"] for r in s["rows"]]
        self.assertFalse(any(r.get("source_resource") == "finance.receipt" for r in permitted))
        limited = [r for r in permitted if r["source_type"] in ("核销", "核销冲回")]
        self.assertEqual(len(limited), 2)
        self.assertTrue(all(not {"document_no","receipt_id","refund_id"} & line.keys() for line in limited))

    def test_revising_business_month_keeps_confirmed_debt_with_its_original_settlement(self):
        """结算移月改变收入归属，已确认应收仍能按建单采用的版本回查。"""
        original = self.settlement(settlement_amount="800.00")
        debt = self.debt("AR-ORIGINAL", original)
        original.refresh_from_db()
        self.post(f"{self.income}{original.pk}/revise/", {
            "request_key": "move-to-september", "action_version": version(original),
            "business_period_month": "2026-09-01", "settlement_period_month": "2026-09-01",
            "settled_at": "2026-09-08T11:00:00+08:00", "recognized_income_amount": "990.00", "settlement_amount": "985.00",
            "source_reference": "双方重签的结算依据", "correction_reason": "双方更正归属月",
        })
        revision = SettlementFeedback.objects.get(supersedes=original)
        self.assertEqual(self.detail()["recognized_income"], "800.00")
        self.post(f"{self.income}{revision.pk}/confirm/", {
            "request_key": "confirm-new-month", "action_version": version(revision),
        })
        august = self.detail()
        september = self.detail("2026-09")
        self.assertEqual((august["recognized_income"], august["remaining_amount"]), (None, "1000.00"))
        self.assertEqual((september["recognized_income"], september["remaining_amount"]), ("985.00", None))
        line, = [row for section in august["sections"] for row in section["rows"]
                 if row.get("source_resource") == "finance.receivable"]
        self.assertEqual((line["source_id"], line["settlement_feedback_id"]), (debt.pk, original.pk))

    def test_missing_sources_zero_and_partial_totals_remain_distinct(self):
        empty = self.detail()
        self.assertIsNone(empty["actual_settlement"])
        self.assertIsNone(empty["recognized_income"])
        self.assertEqual(empty["income_status"], "待确认")
        self.settlement(settlement_amount="0", recognized_income_amount="0")
        zero = self.detail()
        self.assertEqual((zero["actual_settlement"], zero["recognized_income"], zero["income_status"]),
                         ("0.00", "0.00", "已确认"))
        self.settlement("SECOND", settlement_amount=None)
        partial = self.detail()
        self.assertIsNone(partial["actual_settlement"])
        self.assertIsNone(partial["recognized_income"])
        self.assertEqual(partial["income_status"], "待核对")

    def test_scoped_fields_evidence_and_historical_project_department(self):
        self.settlement(settlement_amount="800")
        full = [r for s in self.detail()["sections"] for r in s["rows"] if r["source_type"] == "项目归属版本"]
        self.assertEqual(full[0]["revision_no"], self.p.versions.get().revision_no)
        viewer = create_operator(admin=self.admin, catalog=get_catalog(), username="ledger_reader", password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,),
            rights={"finance.project_income":"view", "finance.income":"view","pm.project":"view"}, menus={"finance.project_income"},
            read_fields={"finance.project_income":{"period_month","recognized_income","income_status","project_name","evidence"},
                "pm.project":{"name"},
                "finance.income":{"settlement_amount","settled_at","status_code"}})
        sign_in(self.client, viewer.username)
        entry = self.detail()
        self.assertEqual(entry["recognized_income"], "800.00")
        self.assertNotIn("actual_settlement", entry)
        rows = {r["source_type"]: r for section in entry["sections"] for r in section["rows"]}
        self.assertEqual(rows.keys(), {"已确认结算","项目归属版本"})
        self.assertFalse({"actual_settlement","document_no","source_reference","revision_no"} & rows["已确认结算"].keys())
        self.assertEqual(rows["项目归属版本"]["project_name"], self.p.name)
        self.assertNotIn("revision_no", rows["项目归属版本"])
        self.assertEqual(self.client.get(f"{self.report}{self.projects[1].pk}/", {"period_month":"2026-08"}).status_code, 403)
        # 八月确认的原单保留原部门；混有转入部门的新结算时，月合计需同时读到两边来源。
        self.p.department = self.other
        self.p.save(update_fields=["department"])
        self.add_version(self.p, self.other, 9, 2)
        historic = self.detail()
        self.assertEqual(historic["recognized_income"], "800.00")
        self.assertEqual([s["title"] for s in historic["sections"]], ["结算依据"])
        outside = record_settlement_feedback(project_id=self.p.pk, feedback_key="transfer-later", business_period_month=date(2026,8,1),
            settlement_period_month=date(2026,9,1), feedback_kind_code="SETTLEMENT", financial_record_key="新部门结算",
            occurred_at=timezone.make_aware(datetime(2026,8,16)), source_record_key="transfer-later", source_version_key="1", settlement_amount="50")
        confirm_settlement_feedback(outside.pk)
        combined = self.detail()
        self.assertNotIn("recognized_income", combined)
        self.assertEqual(combined["sections"], [])
        self.assertEqual(self.client.get(self.report, {"period_month":"2026-09"}).json()["count"], 0)

    def test_imported_duplicate_document_number_uses_same_collation_as_reconciliation(self):
        original = self.settlement("SET8", settlement_amount="1000")
        duplicate = record_settlement_feedback(project_id=self.p.pk, feedback_key="other-import-chain",
            business_period_month=original.business_period_month, settlement_period_month=original.settlement_period_month,
            feedback_kind_code="SETTLEMENT", financial_record_key="set8", occurred_at=original.occurred_at,
            source_record_key="old-import", source_version_key="1", recognized_income_amount="1", settlement_amount="1")
        confirm_settlement_feedback(duplicate.pk)
        report = self.detail()
        other = self.client.get(f"/api/finance/reconciliation/{self.p.pk}/", {"period_month": "2026-08"}).json()
        self.assertIsNone(other["month_income"])
        self.assertEqual(report["recognized_income"], other["month_income"])
        self.assertIsNone(report["actual_settlement"])
        self.assertEqual(report["income_status"], "待核对")

    def test_monthly_gsv_amount_permission_does_not_grant_original_document_fields(self):
        metric = MonthlyMetric.objects.create(project=self.p, project_version=self.p.versions.get(), period_month=date(2026,8,1),
            final_gsv="987.123456", source_system_code="MANUAL", source_record_key="restricted-document",
            source_version_key="restricted-version", source_line_key="restricted-line", source_reference="restricted-note",
            live_duration_seconds=0, input_manifest_digest="a"*64, input_manifest={}, status_code="CONFIRMED", confirmed_at=timezone.now())
        original_url = f"/api/pm/monthly-metrics/{metric.pk}/"
        original = self.client.get(original_url).json()
        self.assertEqual((original["source_record_key"], original["source_line_key"]), ("restricted-document","restricted-line"))
        full = next(r for s in self.detail()["sections"] for r in s["rows"] if r["source_type"] == "项目月指标")
        self.assertEqual((full["document_no"],full["source_line"],full["source_reference"]),
                         ("restricted-document","restricted-line","restricted-note"))
        for field, expected in (("source_summary", {"source_reference": "restricted-note"}),
                                ("source_record_key", {"document_no": "restricted-document"}),
                                ("source_line_key", {"source_line": "restricted-line"})):
            with self.subTest(field=field):
                user = create_operator(admin=self.admin, catalog=get_catalog(), username="metric_"+field, password=PASSWORD,
                    department=self.department, department_ids=(self.department.pk,),
                    rights={"finance.project_income":"view","pm.month_metric":"view"}, menus={"finance.project_income","pm.month_metric"},
                    read_fields={"finance.project_income":{"period_month","actual_gsv","evidence"},
                                 "pm.month_metric":{"period_month","final_gsv",field}})
                sign_in(self.client, user.username)
                original = self.client.get(original_url).json()
                self.assertEqual(original[field], next(iter(expected.values())))
                self.assertEqual(original.keys() & {"source_record_key","source_line_key","source_summary"}, {field})
                record = self.detail()
                self.assertEqual(record["actual_gsv"], "987.123456")
                lines = [r for section in record["sections"] for r in section["rows"]]
                self.assertEqual(lines, [{"source_type":"项目月指标","source_id":metric.pk,"actual_gsv":"987.123456",**expected}])
