"""正式批量输入的月份、金额、整批提交及部门范围。"""
from datetime import date
from decimal import Decimal

from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import SocialInput, WageStandard
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.hr.services.payroll_inputs import get_confirmed_social_input, get_social_input_amounts
from apps.hr.tests.payroll_workbook_data import encoded_book
from apps.org.models import Department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class PayrollWorkbookTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser("batchAdmin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="A", name="本部门")
        self.other = Department.objects.create(code="B", name="其他部门")
        rights = {"hr.employee":"view", "hr.wage_standard":"view import confirm", "hr.social_bill":"view import confirm"}
        create_operator(admin=admin, catalog=catalog, username="bookhr", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), rights=rights, menus=("hr.employee",))
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, "bookhr")
        self.job = self.hire("0001", self.dept)
        self.hire("0002", self.dept)
        self.hire("0003", self.other)
        self.month = date(2026, 1, 1)

    def hire(self, number, department):
        return hire_employee(full_name=number, employee_no=number, hired_on=date(2025,1,1),
                             assignment=AssignmentDetails(department.pk, "员工", "REGULAR"))

    def preview(self, kind, rows, source="核签账单"):
        body = {"source_record_key":source, "workbook_data":encoded_book(kind, rows)}
        url = f"/api/hr/payroll-import/{kind}/"
        data = submit(self.client, url+"preflight/", body)
        self.assertEqual(data.status_code,200)
        return url+"commit/", body, data.json()

    def test_review_uses_prepared_dates_amounts_and_keeps_explicit_zero(self):
        from apps.infra.models import AuditLog
        amounts = ["90071992547409.91", "0", "15.19", "10.00", None, "1.01", "2.02", "3.03", "4.04"]
        url, body, data = self.preview("wage", [["0001", "2026-01-01", "2026-02-01", *amounts]])
        review = data["rows"][0]["review"]
        self.assertEqual((review["valid_from"], review["valid_to"], review["total"]),
                         ("2026-01-01", "2026-02-01", "90071992547445.20"))
        self.assertEqual(review["items"][1], {"name": "岗位工资", "policy": "PRORATE", "amount": "0.00"})
        self.assertNotIn("餐费补贴", [item["name"] for item in review["items"]])
        self.assertEqual(review["items"][-1]["policy"], "NOT_PRORATE")
        audit = AuditLog.objects.get(action="policy.read", resource_code="hr.wage_standard",
                                     detail__operation="workbook.review")
        self.assertEqual(audit.detail, {"operation": "workbook.review"})
        for expected in ("READY", "REUSE"):
            result = submit(self.client, url, {**body, "preview_token": data["preview_token"]}).json()["rows"][0]
            self.assertEqual((result["status"], result["review"]), (expected, review))
        self.assertEqual(WageStandard.objects.count(), 1)
        for base in ("0", None):
            row = self.preview("social", [["0001", "2026-01", base, "100.05", "0", "1", "210", "20", "0"]])[2]["rows"][0]
            self.assertEqual(row["review"]["contribution_base"], "0.00" if base else None)
            self.assertEqual(row["review"]["period_month"], "2026-01")
            self.assertEqual(row["review"]["items"][1], {"name": "医疗", "personal": "0.00", "employer": "20.00"})
            self.assertEqual((row["personal_amount"], row["employer_amount"]), ("101.05", "230.00"))

    def test_committed_origin_is_exact_for_person_period_replay_and_superseded_draft(self):
        for kind, rows, path, query in [
            ("wage", [["0001", "2026-01-01", None, "1100"], ["0002", "2026-01-01", None, "2000"]],
             "wage-standards", {}),
            ("social", [[n, "2026-01", None, 1, 2, 3, 4, 5, 6] for n in ("0001", "0002")],
             "social-bills", {"month":"2026-01"}),
        ]:
            url, body, preview = self.preview(kind, rows)
            self.assertNotIn("origin", preview["rows"][0])
            params = {**body, "preview_token":preview["preview_token"]}
            fresh = submit(self.client, url, params).json()["rows"]
            again = submit(self.client, url, params).json()["rows"]
            origin = fresh[0]["origin"]
            self.assertEqual(again[0]["origin"], origin)
            self.assertEqual(origin["assignment_id"], self.job.assignments.get().pk)
            endpoint = f"/api/hr/employees/{origin['assignment_id']}/{path}/"
            params = {**query, "source_id":origin["id"]}
            saved = self.client.get(endpoint, params).json()["results"][0]
            self.assertEqual((saved["id"], saved["version"], saved["status"]), (origin["id"], 1, "DRAFT"))
            self.assertTrue(saved["can_confirm"])
            for other in (fresh[1]["origin"]["id"], 999999999):
                self.assertEqual(self.client.get(endpoint, {**params, "source_id":other}).json()["count"], 0)
            self.assertEqual(self.client.get(endpoint, {**params, "source_id":"-1"}).status_code, 400)
            if kind == "social":
                self.assertEqual(self.client.get(endpoint, {**params, "month":"2026-02"}).json()["count"], 0)
                correction = [*rows[0], 1, "核签更正"]
            else:
                correction = [*rows[0], *([None] * 8), 1, "核签更正"]
            correction_url, payload, report = self.preview(kind, [correction], "更正来源")
            changed = submit(self.client, correction_url, {**payload, "preview_token":report["preview_token"]}).json()
            self.assertTrue(changed["committed"], changed)
            original = self.client.get(endpoint, params).json()["results"][0]
            self.assertEqual(original["version"], 1)
            self.assertFalse(original["can_confirm"])

    def test_review_omits_amounts_for_outside_unknown_and_invalid_windows(self):
        rows = [[n, "2026-01-01", None, "1200"] for n in ("0001", "0003", "UNKNOWN")]
        url, body, data = self.preview("wage", rows)
        self.assertEqual([("review" in row) for row in data["rows"]], [True, False, False])
        self.assertFalse(submit(self.client, url, {**body, "preview_token": ""}).json()["committed"])
        _, _, result = self.preview("wage", [rows[0], ["0001", "2026-02-01", None, "9999"]])
        self.assertFalse(result["ok"])
        self.assertNotIn("review", next(row for row in result["rows"] if row["status"] == "ERROR"))
        self.assertFalse(WageStandard.objects.exists())

    def test_wage_draft_correction_preflight_commit_retry_and_changed_predecessor(self):
        def commit(rows, source):
            url, body, report = self.preview("wage", rows, source)
            self.assertTrue(report["ok"], report)
            params = body | {"preview_token": report["preview_token"]}
            self.assertTrue(submit(self.client, url, params).json()["committed"])
            return url, params

        original = [["0001", "2026-01-01", None, "900"]]
        commit(original, "工资初稿")
        draft = WageStandard.objects.get()
        correction = ["0001", "2026-01-01", None, "950", *([None] * 8), draft.version_no, "更正基本工资"]
        url, params = commit([correction], "工资更正")
        self.assertTrue(submit(self.client, url, params).json()["committed"])
        corrected = WageStandard.objects.latest("pk")
        self.assertEqual(corrected.corrects_draft_id, draft.pk)
        self.assertIsNone(corrected.supersedes_id)
        correction[-2] = corrected.version_no
        correction[3] = "1000"
        url, body, preview = self.preview("wage", [correction], "工资再更正")
        self.assertTrue(preview["ok"], preview)
        path = f"/api/hr/employees/{self.job.assignments.get().pk}/wage-standards/{corrected.pk}/confirm/"
        self.assertEqual(submit(self.client, path, {}).status_code, 204)
        stale = submit(self.client, url, body | {"preview_token": preview["preview_token"]}).json()
        self.assertEqual(preview["rows"][0]["review"]["previous_version"], corrected.version_no)
        self.assertEqual(preview["rows"][0]["review"]["reason"], "更正基本工资")
        self.assertFalse(stale["committed"])
        self.assertIn("重新预检", stale["file_error"])
        self.assertEqual(WageStandard.objects.count(), 2)

    def test_wage_reuse_and_changed_document(self):
        rows = [[n, "2026-01-01", None, "1000.01", None, None, "50.52"] for n in ("0001","0002")]
        url, body, report = self.preview("wage", rows)
        self.assertTrue(report["ok"],report)
        self.assertFalse(WageStandard.objects.exists())
        for status in ("READY","REUSE"):
            result = submit(self.client,url,{**body,"preview_token":report["preview_token"]}).json()
            self.assertTrue(result["committed"], result)
            self.assertEqual([r["status"] for r in result["rows"]],[status,status])
        self.assertEqual(WageStandard.objects.count(),2)
        standard = WageStandard.objects.get(employment=self.job)
        self.assertEqual(dict(standard.items.values_list("item_code","attendance_policy_code")),
                         {"BASIC":"PRORATE","TRANSPORT":"NOT_PRORATE"})
        rows[0][3] = "1010.01"
        changed = {**body,"workbook_data":encoded_book("wage",rows),"preview_token":report["preview_token"]}
        self.assertFalse(submit(self.client,url,changed).json()["committed"])
        self.assertFalse(self.preview("wage",rows)[2]["ok"])

    def test_adding_overlapping_row_to_existing_wage_draft_rejects_whole_file(self):
        original = ["0001", "2026-01-01", "2026-04-01", "1200"]
        url, body, report = self.preview("wage", [original])
        self.assertTrue(submit(self.client, url, {**body, "preview_token":report["preview_token"]}).json()["committed"])
        # 已登记的行再次出现，与本次新增行一起参与区间校验。
        for rows in ([original, ["0001", "2026-02-01", None, "1300"]],
                     [["0001", "2026-02-01", None, "1300"], original]):
            self.assertFalse(self.preview("wage", rows)[2]["ok"])
        self.assertEqual(WageStandard.objects.count(), 1)
        self.assertTrue(self.preview("wage", [original, ["0001", "2026-04-01", None, "1300"]])[2]["ok"])

    def test_replay_preserves_original_draft_after_another_source_was_confirmed(self):
        rows = [["0001", "2026-01-01", None, "1500"]]
        for source in ("初稿", "核定表"):
            url, body, report = self.preview("wage", rows, source)
            self.assertTrue(submit(self.client, url, {**body,"preview_token":report["preview_token"]}).json()["committed"])
        chosen = WageStandard.objects.get(source_record_key="核定表")
        confirm = f"/api/hr/employees/{self.job.assignments.get().pk}/wage-standards/{chosen.pk}/confirm/"
        self.assertEqual(submit(self.client, confirm, {}).status_code, 204)
        url, body, report = self.preview("wage", rows, "初稿")
        self.assertTrue(report["ok"], report)
        replay = submit(self.client, url, {**body,"preview_token":report["preview_token"]}).json()
        self.assertEqual(replay["rows"][0]["status"], "REUSE")
        self.assertEqual(WageStandard.objects.count(), 2)

    def test_social_bill_confirm_correction_and_separate_totals(self):
        rows = [[n,"2026-01","5000",100,15,2,210,40,5] for n in ("0001","0002")]
        url, body, first = self.preview("social", rows)
        self.assertTrue(first["ok"], first)
        self.assertFalse(SocialInput.objects.exists())
        for state in ("READY","REUSE"):
            result = submit(self.client,url,{**body,"preview_token":first["preview_token"]}).json()
            self.assertTrue(result["committed"], result)
            self.assertEqual([r["status"] for r in result["rows"]],[state,state])
        detail = f"/api/hr/employees/{self.job.assignments.get().pk}/social-bills/"
        item = self.client.get(detail+"?month=2026-01").json()["results"][0]
        self.assertEqual((item["personal"],item["employer"],item["contribution_base"]),("117.00","255.00","5000.00"))
        self.assertEqual(len(item["items"]),6)
        self.assertIsNone(get_confirmed_social_input(employee_id=self.job.employee_id,period_month=self.month))
        self.assertEqual(submit(self.client,detail+str(item["id"])+"/confirm/",{}).status_code,204)
        changed = [*rows[0],1,"单位养老更正"]
        changed[6] = 215
        url, body, second = self.preview("social",[changed],"补充账单")
        self.assertTrue(second["ok"],second)
        self.assertTrue(submit(self.client,url,{**body,"preview_token":second["preview_token"]}).json()["committed"])
        prior = get_confirmed_social_input(employee_id=self.job.employee_id, period_month=self.month)
        self.assertEqual(get_social_input_amounts(prior).employer_amount,Decimal("255.00"))
        replacement = self.client.get(detail+"?month=2026-01").json()["results"][0]
        self.assertEqual((replacement["version"],replacement["personal"],replacement["employer"]),(2,"117.00","260.00"))
        self.assertEqual(submit(self.client,detail+str(replacement["id"])+"/confirm/",{}).status_code,204)
        self.assertEqual(get_confirmed_social_input(employee_id=self.job.employee_id,period_month=self.month).pk,replacement["id"])

    def test_confirmed_import_feeds_net_pay_and_company_cost_separately(self):
        from apps.hr.services.attendance import AttendanceSource, record_attendance_month

        def post(url, data=None):
            response = submit(self.client, url, data or {})
            self.assertEqual(response.status_code, 204, response.content)

        for kind, rows in (
            ("wage", [["0001","2026-01-01",None,"2800",None,None,"50"]]),
            ("social", [["0001","2026-01","5000",100,15,2,210,40,5]]),
        ):
            url, body, report = self.preview(kind, rows)
            self.assertTrue(submit(self.client, url, {**body,"preview_token":report["preview_token"]}).json()["committed"])
        assignment = self.job.assignments.get()
        detail = f"/api/hr/employees/{assignment.pk}/"
        post(f"{detail}wage-standards/{WageStandard.objects.get().pk}/confirm/")
        bill = SocialInput.objects.get()
        post(f"{detail}social-bills/{bill.pk}/confirm/")
        record_attendance_month(employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=self.month,
            unit_code="DAY", required_units="20", credited_units="20", source=AttendanceSource("MANUAL","账单验证","1"), confirm=True)
        sign_in(self.client, "batchAdmin")
        runs = "/api/hr/payroll-runs/"
        post(runs, {"assignment_id":assignment.pk, "period_month":self.month.isoformat()})
        run, = self.client.get(runs).json()["results"]
        self.assertEqual(run["gross_amount"], "2850.00")
        actions = f"{runs}{run['id']}/"
        post(actions+"confirm_gross/")
        post(actions+"register_tax/", {"source_record_key":"回执验证","tax_amount":"20"})
        record, = self.client.get(runs).json()["results"]
        post(actions+"confirm_net/", {"social_input_id":bill.pk, "tax_input_id":record["tax_input_id"]})
        paid, = self.client.get("/api/hr/payroll/").json()["results"]
        self.assertEqual(paid["net_amount"], "2713.00")
        costs = "/api/hr/employee-costs/"
        post(costs, {"payroll_record_ids":[run["id"]], "social_input_id":bill.pk})
        cost, = self.client.get(costs).json()["results"]
        self.assertEqual(Decimal(cost["cost_amount"]), Decimal("3105.00"))
        # 新账单已确认后，工资明细仍须展开确认实发时引用的六笔实缴。
        body = {**self.manual_bill(), "predecessor": bill.pk, "reason": "补记账单"}
        current_path = self.manual_actor()
        post(current_path, body)
        newer = SocialInput.objects.latest("revision_no")
        post(f"{current_path}{newer.pk}/confirm/")
        sign_in(self.client, "batchAdmin")
        result = self.client.get(f"/api/hr/payroll/{paid['id']}/")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertIn("no-store",result.headers["Cache-Control"])
        segment, = result.json()["adopted_wages"]
        self.assertEqual((segment["prorated_base"],segment["fixed_amount"],segment["amount"]),("2800.00","50.00","2850.00"))
        self.assertEqual([(item["name"],item["amount"]) for item in segment["items"]],
                         [("基本工资","2800.00"),("交通补贴","50.00")])
        source = result.json()["adopted_social_bill"]
        self.assertEqual((source["id"],source["version"],source["month"],source["personal"],source["employer"]),
                         (bill.pk,1,"2026-01","117.00","255.00"))
        self.assertEqual(len(source["items"]),6)
        self.assertEqual(result.json()["net_amount"],"2713.00")

    def manual_actor(self, actions="view create confirm"):
        """单独授予手工办理，用原有仅导入角色检查权限边界。"""
        create_operator(admin=User.objects.get(username="batchAdmin"), catalog=get_catalog(),
            username="manualhr", password=PASSWORD, department=self.dept, department_ids=(self.dept.pk,),
            rights={"hr.employee": "view", "hr.social_bill": actions}, menus=("hr.employee",))
        sign_in(self.client, "manualhr")
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = "manual-first"
        return f"/api/hr/employees/{self.job.assignments.get().pk}/social-bills/"

    def manual_bill(self):
        return {"month": "2026-01", "reference": "一月核签原单", "contribution_base": "5000",
                "amounts": {"PERSONAL": {"PENSION": "100.01", "MEDICAL": "15.02", "UNEMPLOYMENT": "0"},
                            "EMPLOYER": {"PENSION": "210", "MEDICAL": "40", "UNEMPLOYMENT": "5"}}}

    def test_manual_and_import_share_versions_and_confirmation(self):
        # Excel 来源已确认，手工更正与后续 Excel 更正仍在同一个人月中排版本。
        url, payload, preview = self.preview("social", [["0001","2026-01",5000,100,15,2,210,40,5]])
        self.assertTrue(submit(self.client,url,{**payload,"preview_token":preview["preview_token"]}).json()["committed"])
        first = SocialInput.objects.get()
        path = self.manual_actor()
        self.assertEqual(submit(self.client, f"{path}{first.pk}/confirm/", {}).status_code, 204)
        body = {**self.manual_bill(), "predecessor": first.pk, "reason": "核签账单个人金额更正"}
        for _ in range(2):
            self.assertEqual(submit(self.client, path, body).status_code, 204)
        bill = SocialInput.objects.latest("revision_no")
        self.assertEqual((SocialInput.objects.count(), bill.items.count()), (2, 6))
        self.assertEqual(get_confirmed_social_input(employee_id=self.job.employee_id, period_month=self.month), first)
        self.assertEqual(submit(self.client,path,{**body,"reference":"改变同一提交内容"}).status_code,400)
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = "other-correction"
        self.assertEqual(submit(self.client, path, body).status_code, 400)
        current, prior = self.client.get(path+"?month=2026-01").json()["results"]
        self.assertEqual((current["personal"],current["employer"],current["can_replace"]), ("115.03","255.00", True))
        self.assertFalse(prior["can_replace"])
        self.assertTrue(prior["effective"])
        self.assertFalse(current["effective"])
        self.assertEqual(submit(self.client, f"{path}{bill.pk}/confirm/", {}).status_code, 204)
        self.assertEqual(get_confirmed_social_input(employee_id=self.job.employee_id, period_month=self.month), bill)
        sign_in(self.client, "bookhr")
        url, payload, preview = self.preview("social", [["0001","2026-01",5000,100,15,2,210,45,5,2,"单位补缴"]],"补缴批次")
        self.assertTrue(submit(self.client,url,{**payload,"preview_token":preview["preview_token"]}).json()["committed"])
        self.assertEqual(SocialInput.objects.latest("revision_no").supersedes_id,bill.pk)

    def test_manual_new_bill_zero_missing_values_and_scope(self):
        path = self.manual_actor()
        body = self.manual_bill()
        self.assertTrue(self.client.get(path+"?month=2026-01").json()["can_create"])
        for invalid in ({"reference":" "},{"personal":"999"},{"month":[]},{"contribution_base":"-1"},
                        {"amounts":{}}, {"amounts":{**body["amounts"], "PERSONAL":{"PENSION":"0"}}}):
            self.assertEqual(submit(self.client, path, {**body, **invalid}).status_code,400)
        for value in (None, True, "-1", "0.002"):
            amounts = {**body["amounts"],"PERSONAL":{**body["amounts"]["PERSONAL"],"PENSION":value}}
            self.assertEqual(submit(self.client,path,{**body,"amounts":amounts}).status_code,400)
        self.assertFalse(SocialInput.objects.exists())
        for _ in range(2):
            self.assertEqual(submit(self.client,path,body).status_code,204)
        self.assertEqual(SocialInput.objects.count(),1)
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = "scope-check"
        first = SocialInput.objects.get()
        self.assertEqual(submit(self.client,path,{**body,"predecessor":first.pk}).status_code,400)
        transfer_assignment(employment_id=self.job.pk,effective_on=date(2026,1,15),
                            assignment=AssignmentDetails(self.other.pk,"运营","REGULAR"))
        transfer_assignment(employment_id=self.job.pk,effective_on=date(2026,2,1),
                            assignment=AssignmentDetails(self.dept.pk,"运营","REGULAR"))
        current = self.job.assignments.latest("valid_from")
        moved_path = f"/api/hr/employees/{current.pk}/social-bills/"
        self.assertEqual(submit(self.client,moved_path,{**body,"predecessor":first.pk,"reason":"更正"}).status_code,403)
        sign_in(self.client, "bookhr")
        self.assertFalse(self.client.get(moved_path+"?month=2026-02").json()["can_create"])
        self.assertEqual(submit(self.client,moved_path,{**body,"month":"2026-02"}).status_code,403)
        self.assertEqual(SocialInput.objects.count(),1)

    def test_manual_rechecks_sensitive_field_and_revocation(self):
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import replace_authorizations

        path = self.manual_actor()
        detail = path + "?month=2026-01"
        body = self.manual_bill()
        self.assertTrue(self.client.get(detail).json()["can_create"])
        admin = User.objects.get(username="batchAdmin")
        replace_authorizations(actor=admin, catalog=get_catalog(), role_id=Role.objects.get(code="manualhr").pk,
                               menus=(), grants=())
        self.assertEqual(submit(self.client,path,body).status_code,403)
        create_operator(admin=admin, catalog=get_catalog(), username="hiddenhr", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), menus=("hr.employee",),
            rights={"hr.employee":"view","hr.social_bill":"view create"}, read_fields={"hr.social_bill":set()})
        sign_in(self.client, "hiddenhr")
        self.assertEqual(self.client.get(detail).status_code,403)
        self.assertEqual(submit(self.client,path,body).status_code,403)
        self.assertFalse(SocialInput.objects.exists())

    def test_errors_unknown_and_outside_share_no_write(self):
        rows = [[n,"2026-01",5000,100,15,2,210,40,5] for n in ("0001","0003","UNKNOWN")]
        url, body, result = self.preview("social",rows)
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"][1]["messages"],result["rows"][2]["messages"])
        self.assertFalse(submit(self.client,url,{**body,"preview_token":""}).json()["committed"])
        self.assertFalse(SocialInput.objects.exists())
        for bad in (rows[0][:-1], [*rows[0][:-1], "=1+1"], [*rows[0][:-1], "-1"]):
            self.assertFalse(self.preview("social",[bad])[2]["ok"])
        self.assertFalse(self.preview("social",[rows[0],rows[0]])[2]["ok"])
        self.assertTrue(self.preview("social",[[*rows[0][:-1],"0"]])[2]["ok"])

    def test_month_scope_is_rechecked_on_commit(self):
        # 一月中途调出、二月调回。现职仍可见，一月全月社保需要两个部门范围。
        rows = [["0001","2026-01",5000,100,15,2,210,40,5]]
        url, body, report = self.preview("social",rows)
        self.assertTrue(report["ok"],report)
        for day, department in ((date(2026,1,20),self.other),(date(2026,2,1),self.dept)):
            transfer_assignment(employment_id=self.job.pk,effective_on=day,
                                assignment=AssignmentDetails(department.pk,"员工","REGULAR"))
        result = submit(self.client,url,{**body,"preview_token":report["preview_token"]}).json()
        self.assertFalse(result["committed"],result)
        self.assertFalse(SocialInput.objects.exists())
        current = self.job.assignments.order_by("-valid_from").first()
        self.assertEqual(self.client.get(f"/api/hr/employees/{current.pk}/social-bills/?month=2026-01").status_code,403)
