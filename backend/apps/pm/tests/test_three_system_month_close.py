"""独立岗位通过正式 Session/CSRF 接口办理同一业务月，逐笔核对工资、收入与项目月结。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import ReimbursementPaymentLine
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.tests.processing_fixtures import MONTH, ZONE, create_employee
from apps.org.models import Department
from apps.pm.models import LiveParticipant, LiveSession, MonthResult, PerformanceAttribution, SessionMetric, Shift
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


PM, HR, FIN = "/api/pm/", "/api/hr/", "/api/finance/"


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ThreeSystemMonthCloseTests(TestCase):
    def setUp(self):
        self.catalog = get_catalog()
        self.root = User.objects.create_superuser("round_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="MONTH-CLOSE", name="样本项目部")
        self.job, self.assignment, self.social = create_employee("MONTH-HOST", self.dept, with_attendance=False)
        # 此样本按主播实播时长分摊；项目负责人单独建档。
        self.lead = hire_employee(full_name="联调项目负责人", employee_no="MONTH-LEAD", hired_on=MONTH,
                                  assignment=AssignmentDetails(self.dept.pk, "项目负责人", "REGULAR"))
        self.users, self.clients, self.tokens = {}, {}, {}

        self.operator("pm", {"pm.client":"view create", "pm.room":"view create", "pm.project":"view create",
                     "pm.project_room":"view", "pm.member":"view create", "pm.shift":"view create",
                     "pm.live_session":"view create confirm", "pm.participant":"view create confirm",
                     "pm.live_interval":"view create confirm", "pm.attribution":"view create confirm",
                     "pm.labor_share":"view create", "pm.close_review":"view close_month", "pm.month_result":"view",
                     "hr.employee":"view", "hr.department":"view", "hr.employee_cost":"view"})
        self.operator("hr", {"hr.employee":"view", "hr.monthly_roi":"view confirm", "pm.project_room":"view",
                     "hr.attendance_month":"view create confirm", "hr.roi_plan":"view create",
                     "hr.payroll_run":"view create confirm_gross register_tax confirm_net", "hr.payroll":"view",
                     "hr.employee_cost":"view create confirm_cost"})
        self.operator("finance", {"pm.project":"view", "finance.income":"view create confirm", "finance.project_income":"view",
                     "finance.reconciliation":"view", "finance.invoice":"view create confirm", "finance.receipt":"view create confirm",
                     "finance.receivable":"view create confirm allocate reverse", "finance.reimbursement":"view create submit finance_approve pay_line"})
        for who, cmd in (("dept_manager","dept_approve"), ("leader","lead_approve"), ("general","general_approve")):
            self.operator(who, {"finance.reimbursement":f"view {cmd}"})

    def operator(self, who, rights):
        """每一岗独立账号与授权。部门业务按选定部门，只有全局目录使用 ALL。"""
        actor = create_operator(admin=self.root, catalog=self.catalog, username="round_" + who, password=PASSWORD,
                                department=self.dept, department_ids=(self.dept.pk,), rights=rights, menus=rights)
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client, actor.username).status_code, 200)
        self.users[who], self.clients[who] = actor, client
        self.tokens[who] = client.get("/api/core/auth/csrf/").json()["csrf_token"]

    def post(self, who, url, body=None, *, key=None, expected=204):
        headers = {"HTTP_X_CSRFTOKEN":self.tokens[who]}
        if key:
            headers["HTTP_IDEMPOTENCY_KEY"] = key
        response = self.clients[who].post(url, body or {}, content_type="application/json", **headers)
        self.assertEqual(response.status_code, expected, f"{who} POST {url} {response.content}")

    def get(self, who, url, query=None):
        response = self.clients[who].get(url, query or {})
        self.assertEqual(response.status_code, 200, f"{who} GET {url} {response.content}")
        return response.json()

    def project(self, name, room_code, client_id):
        self.post("pm", PM+"rooms/", {"room_code":room_code, "name":name + "直播间"})
        room_id = next(r["id"] for r in self.get("pm", PM+"rooms/")["results"] if r["room_code"] == room_code)
        body = dict(client_id=client_id, department_id=self.dept.pk, name=name, starts_on="2026-11-01",
                    room_ids=[room_id], leader_id=self.lead.employee_id, host_ids=[self.job.employee_id], target_month="2026-11-01",
                    target_gsv="20000", target_settlement="1000", target_roi="2", base_service_fee="100", commission_rate="0.01")
        self.post("pm", PM+"projects/", body, key="open-" + room_code)
        project_id = next(r["id"] for r in self.get("pm",PM+"projects/")["results"] if r["name"] == name)
        link_id = next(r["id"] for r in self.get("pm",PM+"project-rooms/")["results"] if r["project_id"] == project_id)
        self.post("pm", PM+"members/", dict(project_room_id=link_id, employee_id=self.job.employee_id, role_code="HOST",
                                           valid_from="2026-11-01"))
        member_id = next(r["id"] for r in self.get("pm",PM+"members/")["results"] if r["project_room_id"] == link_id
                         and r["employee_id"] == self.job.employee_id and r["role_code"] == "HOST")
        return project_id, link_id, member_id

    def live(self, data, day, gsv=None, spend=None):
        _, room_id, member_id = data
        begin = datetime(2026,11,day,8,tzinfo=ZONE)
        finish = begin + timedelta(hours=10)
        def save(slug, body, key):
            self.post("pm", PM + slug + "/", body, key=f"day-{day}-{key}")
        def confirm(slug, row):
            self.post("pm", f"{PM}{slug}/{row.pk}/confirm/", key=f"confirm-{slug}-{day}")
        save("shifts",dict(project_room_id=room_id, shift_code="A", business_date=begin.date().isoformat(),
             host_id=self.job.employee_id, planned_start_at=begin.isoformat(), planned_end_at=(begin+timedelta(hours=9)).isoformat()), "shift")
        planned = Shift.objects.get(project_room_id=room_id, business_date=begin.date())
        save("live-sessions", dict(project_room_id=room_id, business_date=begin.date().isoformat(),
             actual_start_at=begin.isoformat(), actual_end_at=finish.isoformat(), planned_shift_id=planned.pk), "live")
        session = LiveSession.objects.get(project_room_id=room_id, business_date=begin.date())
        confirm("live-sessions", session)
        save("participants",dict(session_id=session.pk, member_id=member_id, joined_at=begin.isoformat(),
             left_at=finish.isoformat(), performance_share="1"), "person")
        participant = LiveParticipant.objects.get(session=session)
        confirm("participants", participant)
        if gsv is not None:
            save("live-intervals",dict(session_id=session.pk, interval_start_at=begin.isoformat(), interval_end_at=finish.isoformat(),
                 gmv=gsv, ad_spend=spend, source_reference=f"场次-{day}"), "interval")
            metric = SessionMetric.objects.get(session=session)
            confirm("live-intervals", metric)
            save("attributions",dict(participant_id=participant.pk, session_metric_id=metric.pk, personal_gsv=gsv,
                 personal_ad_spend=spend, source_reference=f"个人-{day}"), "attr")
            confirm("attributions", PerformanceAttribution.objects.get(live_participant=participant))

    def confirm_attendance(self):
        """HR 填写并确认本月计薪出勤；工资记录必须指向这次确认的版本。"""
        url = HR + "attendance-months/"
        fields = {"assignment_id": self.assignment.pk, "period_month": MONTH.isoformat(), "unit_code": "DAY",
                  "required_units": "20", "credited_units": "20", "source_reference": "ROUND-ATT-11 签核出勤表"}
        self.post("hr", url, fields, key="round-attendance")
        attendance, = self.get("hr", url)["results"]
        confirm_url = f"{url}{attendance['id']}/confirm/"
        self.post("pm", confirm_url, expected=403)
        self.post("hr", confirm_url, key="confirm-round-attendance")
        confirmed, = self.get("hr", url)["results"]
        self.assertEqual(confirmed["status_code"], "CONFIRMED")
        return confirmed["id"]

    def bind_monthly_roi(self, link_id, member_id):
        """由 HR 试算并发布本房间角色的零计薪方案，再从成员月绩效找到绑定。"""
        url = HR + "roi-plans/"
        fields = {"project_room_id": link_id, "role_code": "HOST", "plan_name": "11月主播 ROI 核对",
                  "valid_from": MONTH.isoformat(), "payout_mode": "METRIC_ONLY",
                  "sample_gsv": "18000", "sample_spend": "8000", "expected_roi": "2.25"}
        self.post("pm", url, fields, key="pm-roi-denied", expected=403)
        self.post("hr", url, fields, key="hr-round-roi")
        binding, = self.get("hr", url)["results"]
        options = self.get("hr", f"{HR}monthly-roi/{member_id}/", {"period_month": "2026-11"})["choices"]
        self.assertIn(binding["id"], [row["id"] for row in options["plans"]])
        return binding["id"]

    def payroll(self, a):
        _, link_id, member_id = a
        attendance_id = self.confirm_attendance()
        binding_id = self.bind_monthly_roi(link_id, member_id)
        url = f"{HR}monthly-roi/{member_id}/"
        criteria = {"period_month":"2026-11","employment_id":self.job.pk,"member_plan_id":binding_id}
        report = self.get("hr", url, criteria)
        self.assertEqual([Decimal(report[k]) for k in ("personal_gsv","personal_ad_spend","roi")],
                         [Decimal("18000"),Decimal("8000"),Decimal("2.25")])
        data = criteria | {"version": report["version"]}
        self.post("pm", url+"confirm/", data, expected=403)
        self.post("hr", url+"confirm/", data)
        evaluated = self.get("hr",url,criteria)["history"]["result_id"]
        runs = HR+"payroll-runs/"
        self.post("hr",runs,dict(assignment_id=self.assignment.pk, period_month=MONTH.isoformat(), performance_ids=[evaluated]))
        row, = self.get("hr",runs)["results"]
        self.assertEqual(row["attendance_id"], attendance_id)
        self.assertIn(str(evaluated),str(row["performance_ids"]))
        self.assertEqual(Decimal(row["gross_amount"]),1000)
        line = f"{runs}{row['id']}/"
        self.post("hr",line+"confirm_gross/")
        self.post("hr",line+"register_tax/",{"source_record_key":"TAX-ROUND-11","tax_amount":"20"})
        gross, = self.get("hr",runs)["results"]
        self.post("hr",line+"confirm_net/",dict(social_input_id=self.social.pk,tax_input_id=gross["tax_input_id"]))
        net, = self.get("hr",HR+"payroll/")["results"]
        self.assertEqual(Decimal(net["net_amount"]),880)
        costs = HR+"employee-costs/"
        self.post("hr",costs,dict(payroll_record_ids=[row["id"]],social_input_id=self.social.pk))
        cost, = self.get("hr",costs)["results"]
        self.assertEqual(Decimal(cost["cost_amount"]),1200)
        self.post("hr",f"{costs}{cost['id']}/confirm_cost/")
        self.post("pm",PM+"labor-shares/",{"cost_id":cost["id"]})
        shares = self.get("pm",PM+"labor-shares/")["results"]
        self.assertCountEqual([Decimal(s["allocated_amount"]) for s in shares], [360, 840])
        project_share, = [s for s in shares if s["project_id"] == a[0]]
        self.assertEqual(Decimal(project_share["allocated_amount"]), 360)
        self.assertEqual(len({s["payroll_versions"] for s in shares}),1)
        self.assertTrue(all(str(row["id"]) in s["payroll_versions"] and str(self.social.pk) in s["social_versions"] for s in shares))
        return project_share["id"]

    def income_and_receivables(self, project):
        income = FIN+"income/"
        self.post("finance", income, dict(project_id=project, settlement_no="SET-ROUND-11", business_period_month="2026-11-01",
                  settlement_period_month="2026-12-01", settled_at="2026-11-30T23:59:59+08:00",
                  settlement_amount="1250", recognized_income_amount="1000",
                  source_reference="项目A十一月确认结算单", request_key="round-income"))
        source, = self.get("finance",income,{"period_month":"2026-11"})["results"]
        self.post("finance",f"{income}{source['id']}/confirm/",dict(request_key="round-sign",action_version=source["action_version"]))
        invoices = FIN+"invoices/"
        selected, = self.get("finance", invoices+"settlement-options/", {
            "project_id": project, "period_month": "2026-11", "settlement_feedback_id": source["id"],
        })["results"]
        self.assertEqual((selected["id"], selected["settlement_no"], Decimal(selected["suggested_gross_amount"])),
                         (source["id"], "SET-ROUND-11", 1250))
        # 财务按原结款 1,250 元核对本次票面 1,060 元，保留客户确认的分次开票依据。
        reason = "客户签收本次开票 1,060 元，余款待另行核对"
        self.post("finance",invoices,dict(project_id=project,business_period_month="2026-11-01",settlement_period_month="2026-12-01",
                  issued_on="2026-12-02",subject_code="A", issuer_name="合成主体",invoice_type="电子普票",invoice_no="INV-ROUND",
                  gross_amount="1060",net_amount="1000",tax_amount="60",settlement_feedback_id=selected["id"],
                  initial_adjustment_reason=reason,source_record_key="SET-ROUND-11",request_key="round-invoice"))
        inv, = self.get("finance",invoices)["results"]
        self.post("finance",f"{invoices}{inv['id']}/confirm/",dict(request_key="round-invoice-confirm",action_version=inv["action_version"]))
        signed = self.get("finance", f"{invoices}{inv['id']}/")
        self.assertEqual((signed["settlement_feedback_id"], signed["initial_adjustment_reason"]), (source["id"], reason))
        self.assertEqual((Decimal(signed["suggested_gross_amount"]), Decimal(signed["gross_amount"])), (1250, 1060))
        ars, receipts = FIN+"receivables/", FIN+"receipts/"
        self.post("finance",ars,dict(project_id=project,amount="1000",receivable_no="AR-ROUND",recognized_on="2026-11-30",
                  due_on="2026-11-30",settlement_feedback_id=source["id"],source_record_key="SET-ROUND-11",request_key="round-ar"))
        ar, = self.get("finance",ars,{"as_of":"2026-12-31"})["results"]
        path = f"{ars}{ar['id']}/"
        self.post("finance",path+"confirm/")
        for when, amount in (("2026-11-30","300"),("2026-12-03","500")):
            self.post("finance",receipts,dict(project_id=project,financial_record_key="R"+amount,occurred_at=when+"T13:00:00+08:00",
                      business_period_month="2026-11-01",settlement_period_month=when[:7]+"-01",collection_amount=amount,
                      request_key="cash-"+amount))
            receipt = next(r for r in self.get("finance",receipts)["results"] if r["financial_record_key"] == "R"+amount)
            self.post("finance",f"{receipts}{receipt['id']}/confirm/")
            self.post("finance",path+"allocate/",dict(receipt_id=receipt["id"],effective_on=when,amount=amount,request_key="apply-"+amount))
        ar = self.get("finance",path,{"as_of":"2026-12-03"})
        self.assertEqual((ar["settlement_feedback_id"],ar["balance"]),(source["id"],"200.00"))
        move = next(m["id"] for m in ar["movements"] if Decimal(m["amount"]) == 500)
        self.post("finance",path+"reverse/",dict(allocation_id=move,effective_on="2026-12-05",amount="100",request_key="reverse-100"))
        keys = ("month_income","month_invoiced","month_cash","month_applied","closing_balance")
        for month, expected in (("2026-11",[1250,0,300,300,700]),("2026-12",[0,1060,500,400,300])):
            report = self.get("finance",f"{FIN}reconciliation/{project}/",{"period_month":month})
            self.assertEqual([Decimal(report[key]) for key in keys],expected)
        # 在次月收款和冲回均已发生后回看十一月，项目月台账仍按十一月底的应收计算。
        ledger = self.get("finance", f"{FIN}project-income/{project}/", {"period_month": "2026-11"})
        self.assertEqual((ledger["project_name"], ledger["department_name"]), ("联调A", "样本项目部"))
        amounts = ("planned_gsv", "planned_settlement", "actual_settlement", "recognized_income",
                   "received_amount", "remaining_amount")
        self.assertEqual([Decimal(ledger[field]) for field in amounts], [20000, 1000, 1250, 1250, 300, 700])
        self.assertIn("SET-ROUND-11", str(ledger["sections"]))
        return source["id"]

    def expense_and_close(self, project, allocation_id, settlement_id):
        expenses = FIN+"reimbursements/"
        self.post("finance",expenses,dict(company_name="合成主体",department_id=self.dept.pk, applicant_id=self.job.employee_id,
                  voucher_no="EXP-ROUND-11",attachment_count=0,reimbursement_date="2026-11-18",request_key="expense-round",
                  lines=[dict(project_id=project,category_code="MANAGEMENT",subcategory_code="TRAVEL",amount="80.00")]))
        expense, = self.get("finance",expenses)["results"]
        path = f"{expenses}{expense['id']}/"
        for who,command in (("finance","submit"),("dept_manager","dept_approve"),("leader","lead_approve"),
                            ("finance","finance_approve"),("general","general_approve"),("finance","pay_line")):
            details = self.get(who,path)
            args = dict(action_version=details["action_version"], request_key="rq-"+command)
            if command == "pay_line":
                args.update(approved_line_no="1",paid_on="2026-11-20",payment_reference="BANK-ROUND-80",
                            paid_amount="80.00",expense_category_code="TRAVEL")
            self.post(who,path+command+"/",args)
        event = self.get("finance",path)["payment_history"][0]
        self.assertEqual((event["approval_round"],event["assignment"]),(1,"直接项目"))
        payment = ReimbursementPaymentLine.objects.get()
        close = PM+"close-reviews/"
        preview = next(r for r in self.get("pm",close,{"period_month":"2026-11"})["results"] if r["project_name"] == "联调A")
        self.assertIn("close_month",preview["actions"])
        command = f"{close}{preview['id']}/close_month/"
        body = dict(period_month=MONTH.isoformat(),source_digest=preview["source_digest"],cost_scope="CHECKED",sales_treatment="INCLUDE",
                    management_expense_ids=[payment.expense_input_id])
        self.post("finance",command,body,expected=403)
        for _ in range(2):
            self.post("pm",command,body)
        closed, = [r for r in self.get("pm",PM+"month-results/")["results"] if r["project_id"] == project]
        self.assertEqual([Decimal(closed[k]) for k in ("selected_income_amount","labor_cost","management_cost","total_cost","profit_amount")],
                         [1250,360,80,440,810])
        result = MonthResult.objects.get(pk=closed["id"])
        self.assertEqual(result.sources.get(source_kind_code="EXPENSE").expense_input_id,payment.expense_input_id)
        self.assertEqual(result.sources.get(source_kind_code="SETTLEMENT").settlement_feedback_id,settlement_id)
        self.assertEqual(result.sources.get(source_kind_code="LABOR").labor_allocation_id,allocation_id)
        details = self.get("pm", f"{PM}month-results/{result.pk}/")
        evidence = next(section["rows"] for section in details["sections"] if section["title"] == "本版采用的来源记录")
        payment_row = next(row for row in evidence if row["source_version"] == payment.expense_input_id
                           and "项目费用" in row["source_summary"])
        self.assertIn("付款 BANK-ROUND-80", payment_row["source_document"])
        self.assertIn("终审第 1 轮第 1 行", payment_row["source_document"])
        self.assertTrue(any("结算" in row["source_summary"] and row["source_version"] == settlement_id for row in evidence))
        self.assertTrue(any("人工分摊批次" in row["source_summary"] for row in evidence))

    def test_separate_operators_reconcile_one_month_through_formal_endpoints(self):
        # 固定业务日重放样本，登录与授权均通过实际平台，所有交易写入只经正式 API。
        with patch("django.utils.timezone.now",return_value=datetime(2026,11,1,9,tzinfo=ZONE)):
            self.post("pm",PM+"clients/",{"name":"月度联调客户"},key="open-client")
            buyer, = self.get("pm",PM+"clients/")["results"]
            a = self.project("联调A","11",buyer["id"])
            b = self.project("联调B","12",buyer["id"])
        for day, data in enumerate((("6000","2000"),("12000","6000"),("0","0")),start=2):
            self.live(a,day,*data)
        for day in range(5,12):
            self.live(b,day)
        self.assertEqual((Shift.objects.count(),LiveParticipant.objects.count()),(10,10))
        labor = self.payroll(a)
        income = self.income_and_receivables(a[0])
        with patch("apps.finance.services.payments.timezone.localdate",return_value=date(2026,12,6)):
            self.expense_and_close(a[0],labor,income)
