"""以正式会话检验项目工作台的动作、字段授权与经营记录版本。"""
from base64 import b64encode
from datetime import timedelta
from hashlib import sha256

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Employee
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, MetricCapture, MonthlyMetric, MonthResult, Project, ProjectRoom, ProjectVersion, Shift
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.services.metrics import record_metric_capture
from apps.pm.services.month_results import confirm_month_result
from apps.pm.services.operations import record_project_member
from apps.pm.services.projects import create_client
from apps.pm.tests import test_month_results, test_operating_rollups, test_workbench_business
from apps.rbac.services.authorization import FieldRule, GrantRule


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ProjectActionTests(TestCase):
    setUp = test_workbench_business.WorkbenchBusinessTests.setUp
    post = test_workbench_business.WorkbenchBusinessTests.post
    rules = test_workbench_business.WorkbenchBusinessTests.rules

    def authorize(self, *resources):
        grants = []
        for key in resources:
            spec = self.catalog.resources[key]
            for action in spec.actions:
                fields = tuple(FieldRule(f"{key}.field.{field.key}", "PLAIN", action.allows_write and field.writable)
                               for field in spec.fields if field.needs_permission and (self.role.is_protected or not field.is_sensitive))
                grants.append(GrantRule(f"{key}.action.{action.key}", "ALL", fields=fields))
        self.rules(grants)

    def project(self):
        customer = create_client(name="演练客户",request_key="fixture")
        month = timezone.localdate().replace(day=1)
        project = Project.objects.create(client=customer,department=self.dept,project_code="P0001",code_month=month,
                  sequence_no=1,name="测试项目",create_request_key="fixture",create_request_fingerprint="f"*64,starts_on=month)
        ProjectVersion.objects.create(project=project,revision_no=1,effective_from_at=timezone.now()-timedelta(days=1),
              department=self.dept,department_name_snapshot=self.dept.name,project_name_snapshot=project.name,
              project_status_code=project.status_code,recorded_at=timezone.now())
        room = LiveRoom.objects.create(room_code="01",name="一号直播间")
        link = ProjectRoom.objects.create(project=project,room=room,valid_from=month,
                                 status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        return project, link

    def test_income_plan_preserves_contract_periods_and_monthly_finance_sources(self):
        from decimal import Decimal
        from apps.pm.models import SettlementFeedback
        from apps.pm.services.finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
        from apps.pm.services.project_lifecycle import revise_project_terms
        project, _ = self.project()
        self.authorize("pm.project")
        first = project.starts_on
        middle, later = first + timedelta(days=9), first + timedelta(days=20)
        after = (first + timedelta(days=35)).replace(day=1)
        expected = after + timedelta(days=11)
        base = f"/api/pm/projects/{project.pk}/"

        def read(on):
            response = self.client.get(base+"income-plan/", {"effective_on":on.isoformat()})
            self.assertEqual(response.status_code, 200)
            return response.json()

        def write(action, on, version, **values):
            return self.post(base+action+"/", {"effective_on":on.isoformat(), "plan_version":version,
                             "change_reason":"客户书面确认", **values}).status_code

        opening = revise_project_terms(project_id=project.pk, effective_on=first, terms_reference="原始合同",
                    base_service_fee="550", commission_kind_code="AMOUNT", commission_amount="25", settlement_rate="0.08")
        future = revise_project_terms(project_id=project.pk, effective_on=later, terms_reference="新约定",
                    base_service_fee="700", invoice_tax_rate="0.01")
        self.assertEqual(write("invoice_terms", first, opening.revision_no, invoice_tax_rate="0.06"), 204)
        self.assertEqual(read(first)["invoice_tax_rate"], "0.06000000")
        self.assertEqual(write("invoice_terms", first, opening.revision_no, invoice_tax_rate="0.01"), 400)
        current = project.terms_versions.get(status_code="CONFIRMED", valid_from=first)
        self.assertEqual((current.base_service_fee,current.commission_amount,current.settlement_rate,current.valid_to),
                         (Decimal("550"),Decimal("25"),Decimal("0.08"),later))
        self.assertEqual(write("invoice_terms", middle, current.revision_no, invoice_tax_rate="0.03"),400)
        self.assertEqual(write("invoice_terms", middle, current.revision_no, invoice_tax_rate="0.01"),204)
        self.assertEqual(read(middle-timedelta(days=1))["invoice_tax_rate"], "0.06000000")
        self.assertEqual(read(middle)["invoice_tax_rate"], "0.01000000")
        self.assertEqual(read(later)["terms_version"], future.revision_no)
        self.assertEqual(Decimal(self.client.get(base).json()["project"]["base_service_fee"]), Decimal("550"))

        original = confirm_monthly_finance_input(record_monthly_finance_input(
            project_id=project.pk, period_month=first, source_record_key="month-input", source_version_key="1",
            base_cost="80", project_penalty="20", expense_rate="0.03", sales_expense="5", input_note="月成本依据").pk)
        self.assertEqual(write("collection_plan", first, original.revision_no, expected_collection_on=expected.isoformat()),204)
        self.assertEqual(read(middle)["expected_collection_on"], expected.isoformat())
        self.assertIsNone(read(after)["expected_collection_on"])
        adopted = project.monthly_finance_inputs.get(revision_no=2)
        self.assertEqual((adopted.supersedes_id,adopted.status_code), (original.pk,"CONFIRMED"))
        for key in ("base_cost","project_penalty","expense_rate","sales_expense","input_note"):
            self.assertEqual(getattr(adopted,key),getattr(original,key))
        self.assertFalse(SettlementFeedback.objects.filter(project=project).exists())
        self.assertEqual(write("collection_plan", first, original.revision_no, expected_collection_on=first.isoformat()),400)
        pending = record_monthly_finance_input(project_id=project.pk, period_month=first, source_record_key="month-input",
            source_version_key="3", supersedes_id=adopted.pk, correction_reason="成本待核对", base_cost="90")
        self.assertTrue(read(first)["pending_month_input"])
        self.assertNotIn("collection_plan", read(first)["editable"])
        self.assertEqual(write("collection_plan", first, pending.revision_no, expected_collection_on=first.isoformat()),400)
        self.assertEqual(read(first)["expected_collection_on"], expected.isoformat())

    def test_settlement_preview_uses_previous_confirmed_gsv_and_independent_rate(self):
        from decimal import Decimal
        from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric
        from apps.pm.services.project_lifecycle import revise_project_terms
        project, _ = self.project()
        self.authorize("pm.project", "pm.month_metric")
        prior = project.starts_on
        month = (prior + timedelta(days=32)).replace(day=1)
        url = f"/api/pm/projects/{project.pk}/"
        def read(on=month):
            response = self.client.get(url+"income-plan/", {"effective_on": on.isoformat()})
            self.assertEqual(response.status_code, 200)
            return response.json()
        def write(on, version, rate, fee):
            return self.post(url+"settlement_terms/", {"effective_on": on.isoformat(), "plan_version": version,
                    "settlement_rate": rate, "base_service_fee": fee, "change_reason": "财务核对原合同"}).status_code
        def metric(amount, revision, period=prior, note="平台月度结算凭据"):
            return record_monthly_metric(project_id=project.pk, project_version_id=project.versions.get().pk,
                period_month=period, source_system_code="MANUAL", source_record_key="GS-"+period.isoformat(),
                source_version_key=str(revision), source_line_key="1", input_manifest={}, live_duration_seconds=0,
                final_gsv=amount, gsv_confirmation_note=note)
        initial = revise_project_terms(project_id=project.pk, effective_on=prior, terms_reference="原合同",
            base_service_fee="1500", commission_kind_code="RATE", commission_rate="0.20", invoice_tax_rate="0.06")
        self.assertEqual(read()["settlement_preview"], {"status": "MISSING_TERMS"})
        self.assertEqual(write(month, initial.revision_no, "0.05", "2000"), 204)
        ver = read()["terms_version"]
        self.assertEqual(write(month, initial.revision_no, "0.07", "2000"), 400)
        for rate, fee in ((None,"2000"),("-1","2000"),("0.000000001","2000"),("0.05","-1"),("0.05","500.001")):
            self.assertEqual(write(month, ver, rate, fee), 400)
        saved = project.terms_versions.get(revision_no=ver)
        self.assertEqual((saved.commission_rate,saved.invoice_tax_rate), (Decimal("0.20"), Decimal("0.06")))
        confirm_monthly_metric(metric("900000",1,period=month).pk)
        self.assertEqual(read()["settlement_preview"], {"status": "GSV_UNAVAILABLE"})
        confirm_monthly_metric(metric("100000",1).pk)
        self.assertEqual(read()["settlement_preview"], {"status": "READY", "amount": "7000.00",
            "gsv_month": prior.isoformat()[:7], "gsv": "100000.000000"})
        pending = metric("100000.10",2)
        self.assertEqual(read()["settlement_preview"]["amount"], "7000.00")
        confirm_monthly_metric(pending.pk)
        self.assertEqual(read()["settlement_preview"]["amount"], "7000.01")
        # 月中仅改税率，原经营公式仍可算；新结款率产生不同收费段，不能按整月计算。
        mid = month.replace(day=15)
        self.assertEqual(self.post(url+"invoice_terms/", {"effective_on":mid.isoformat(), "invoice_tax_rate":"0.01",
            "plan_version":ver, "change_reason":"税率调整"}).status_code, 204)
        self.assertEqual(read(mid)["settlement_preview"]["amount"], "7000.01")
        self.assertEqual(write(mid, read(mid)["terms_version"], "0", "0"), 204)
        self.assertEqual(read()["settlement_preview"], {"status": "TERMS_REVIEW"})
        self.assertEqual(read(prior)["base_service_fee"], "1500.00")
        following = (month + timedelta(days=32)).replace(day=1)
        self.assertEqual(read(following)["settlement_preview"]["amount"], "0.00")
        self.assertFalse(project.revenue_estimates.exists())

    def test_settlement_preview_hides_restricted_gsv_and_derived_amount(self):
        from apps.pm.services.project_lifecycle import revise_project_terms
        project, _ = self.project()
        month = (project.starts_on + timedelta(days=32)).replace(day=1)
        url = f"/api/pm/projects/{project.pk}/income-plan/"
        revise_project_terms(project_id=project.pk, effective_on=project.starts_on, terms_reference="已确认",
                             settlement_rate="0.05", base_service_fee="2000")
        metric = MonthlyMetric.objects.create(project=project, project_version=project.versions.get(),
            period_month=project.starts_on, source_system_code="MANUAL",source_record_key="sample",source_version_key="1",
            status_code="CONFIRMED", confirmed_at=timezone.now(), final_gsv="100000", gsv_confirmation_note="账单",
            live_duration_seconds=0,input_manifest_digest="a"*64,input_manifest={})
        def grant(resource, keys):
            return GrantRule(resource+".action.view","DEPT",fields=tuple(FieldRule(resource+".field."+k,state) for k,state in keys))
        project_fields = ("effective_on","starts_on","ends_on","settlement_rate","base_service_fee","settlement_preview")
        view = grant("pm.project", [(k,"PLAIN") for k in project_fields])
        def get():
            return self.client.get(url, {"effective_on":month.isoformat()}).json()
        for state in ("HIDDEN", "MASKED", "PLAIN"):
            gsv = grant("pm.month_metric",[("project_id","PLAIN"),("period_month","PLAIN"),("final_gsv",state)])
            self.rules((view,gsv))
            if state != "PLAIN":
                self.assertEqual(get()["settlement_preview"], {"status":"GSV_UNAVAILABLE"})
        self.assertEqual(get()["settlement_preview"]["amount"], "7000.00")
        project.versions.filter(pk=metric.project_version_id).update(department=self.other)
        self.assertEqual(get()["settlement_preview"], {"status":"GSV_UNAVAILABLE"})
        self.rules((grant("pm.project",[(k,"PLAIN") for k in project_fields if k != "base_service_fee"]),gsv))
        self.assertNotIn("settlement_preview", get())
        self.assertEqual(get()["editable"], [])

    def test_income_plan_requires_readable_fields_action_scope_and_current_access(self):
        project, _ = self.project()
        base = f"/api/pm/projects/{project.pk}/"
        read = GrantRule("pm.project.action.view", "DEPT", fields=tuple(
            FieldRule("pm.project.field."+key, "PLAIN") for key in ("effective_on", "invoice_tax_rate")))
        self.rules((read,))
        response = self.client.get(base+"income-plan/")
        self.assertEqual(response.status_code,200)
        self.assertEqual(set(response.json()), {"effective_on","invoice_tax_rate","editable"})
        self.assertEqual(response.json()["editable"], [])
        data = {"effective_on":project.starts_on.isoformat(), "invoice_tax_rate":"0.01", "plan_version":0,"change_reason":"依据"}
        self.assertEqual(self.post(base+"invoice_terms/", data).status_code,403)
        write = GrantRule("pm.project.action.collection_plan", "DEPT", fields=tuple(
            FieldRule("pm.project.field."+key, "HIDDEN", True) for key in
            ("effective_on","plan_version","expected_collection_on","change_reason")))
        self.rules((read, write))
        proposed = {"effective_on":project.starts_on.isoformat(),"expected_collection_on":project.starts_on.isoformat(),
                    "plan_version":0,"change_reason":"仅样本"}
        self.assertEqual(self.post(base+"collection_plan/", proposed).status_code,403)
        self.assertFalse(project.monthly_finance_inputs.exists())
        project.department = self.other
        project.save(update_fields=["department"])
        self.assertEqual(self.client.get(base+"income-plan/").status_code,403)
        self.rules()
        self.assertEqual(self.client.get(base+"income-plan/").status_code,403)

    def test_monthly_target_catalog_labels_keep_permission_codes_and_menu_path(self):
        """从已同步的目录核对菜单及授予岗位时看到的动作名，原权限编码和路由保持不变。"""
        from apps.rbac.models import Permission, Resource

        code = "pm.monthly_target"
        resource = Resource.objects.get(code=code)
        self.assertEqual(resource.name, "项目月度目标")
        permissions = {row.code: row for row in Permission.objects.filter(resource=resource)}
        self.assertEqual(permissions[f"{code}.menu.manage"].path, "/pm/monthly-targets")
        for key, label in {
            "menu.manage": "项目月度目标", "action.view": "查看目标分解", "action.create": "填报月度目标",
            "action.revise": "更正月度目标", "action.confirm": "确认月度目标",
            "field.revision_no": "目标版本", "field.budget_rule": "目标分解方式",
            "field.daily_breakdown": "每日目标分解",
        }.items():
            with self.subTest(key=key):
                self.assertEqual(permissions[f"{code}.{key}"].name, label)

    def test_calendar_budget_versions_keep_daily_tails_and_effective_month(self):
        from datetime import date
        from apps.finance.services.project_income_sources import get_project_sources
        project, _ = self.project()
        # 闰年二月，只覆盖周五至周日，最后一天为二月二十九日。
        project.starts_on, project.ends_on = date(2032, 2, 27), date(2032, 2, 29)
        project.save(update_fields=["starts_on", "ends_on"])
        self.authorize("pm.monthly_target", "pm.project")
        base = "/api/pm/monthly-targets/"
        data = {"project_id":project.pk, "period_month":"2032-02", "target_gsv":"100", "target_settlement":"10", "target_roi":"2"}
        self.assertEqual(self.post(base,data).status_code, 204)
        self.assertEqual(self.post(base,data).status_code, 204)
        for replacement in ({"target_roi":None},{"target_gsv":"101"},{"period_month":"2032-03-01"}):
            self.assertEqual(self.post(base, {**data, **replacement}).status_code,400)
        self.assertEqual(self.post(base, {**data,"period_month":"2032-03-01"},key="outside").status_code,400)
        month = date(2032, 2, 1)
        def adopted():
            return get_project_sources(list(project.versions.all()),month)[project.pk]["planned_settlement"]
        self.assertIsNone(adopted())
        first = project.monthly_targets.get()
        url = f"{base}{first.pk}/"
        self.assertEqual(self.client.get(url).json()["sections"][0]["title"], "每日目标分解（尾差已计入最后一天）")
        def days():
            return self.client.get(url).json()["sections"][0]["rows"]
        self.assertEqual(days(), [
            {"business_date":"2032-02-27","target_gsv":"33.333333","target_settlement":"3.33"},
            {"business_date":"2032-02-28","target_gsv":"33.333333","target_settlement":"3.33"},
            {"business_date":"2032-02-29","target_gsv":"33.333334","target_settlement":"3.34"}])
        self.assertEqual(self.post(url+"confirm/",{}).status_code,204)
        self.assertEqual(self.post(url+"confirm/",{}).status_code,204)
        self.assertEqual(adopted(),"10.00")
        revised = {"target_gsv":"60","target_settlement":"15","target_roi":"1.5","change_reason":"品牌调整"}
        for _ in range(2):
            self.assertEqual(self.post(url+"revise/", revised, key="correction").status_code,204)
        latest = project.monthly_targets.latest("revision_no")
        self.assertEqual(latest.revision_no,2)
        self.assertEqual(adopted(),"10.00")
        self.assertEqual(self.post(url+"revise/", revised, key="stale").status_code,400)
        self.assertEqual(self.post(f"{base}{latest.pk}/confirm/",{}).status_code,204)
        self.assertEqual(adopted(),"15.00")
        listing = self.client.get(base,{"period_month":"2032-02","project_id":project.pk}).json()
        self.assertEqual([(r["revision_no"],r["is_effective"]) for r in listing["results"]], [(2,True),(1,False)])
        self.assertEqual(days()[2]["target_settlement"],"3.34")
        self.assertNotIn("target_gsv",self.client.get(f"/api/pm/projects/{project.pk}/").json()["project"])

    def test_budget_requires_visible_fields_and_department_before_confirming(self):
        from apps.pm.services.project_lifecycle import record_monthly_target
        project, _ = self.project()
        row = record_monthly_target(project_id=project.pk, period_month=project.starts_on, request_key="calendar-test",
                                    target_gsv="5",target_settlement="10",target_roi="1",split_by_calendar=True)
        base="/api/pm/monthly-targets/"
        detail=f"{base}{row.pk}/"
        resource="pm.monthly_target"
        read = GrantRule(resource+".action.view","DEPT",fields=tuple(FieldRule(resource+".field."+key,"PLAIN")
            for key in ("daily_breakdown","budget_rule","target_settlement","period_month")))
        self.rules((read,GrantRule(resource+".action.confirm","DEPT")))
        result=self.client.get(detail).json()
        self.assertNotIn("project_name",result)
        self.assertTrue(all(set(line)=={"business_date","target_settlement"} for line in result["sections"][0]["rows"]))
        self.assertEqual(self.post(detail+"confirm/",{}).status_code,403)
        self.assertEqual(self.client.get(base,{"project_id":project.pk}).status_code,403)
        project.department=self.other
        project.save(update_fields=["department"])
        self.assertEqual(self.client.get(base).json()["count"],0)
        self.assertEqual(self.client.get(detail).status_code,403)
        self.rules()
        self.assertEqual(self.client.get(base).status_code,403)

    def test_catalog_state_and_referenced_delete(self):
        self.authorize("pm.client", "pm.room")
        project, link = self.project()
        base = f"/api/pm/clients/{project.client_id}/"
        self.assertEqual(self.post(base+"edit/",{"name":"新名称"}).status_code,204)
        self.assertEqual(self.post(base+"disable/",{}).status_code,204)
        actions = self.client.get("/api/pm/clients/").json()["results"][0]["actions"]
        self.assertIn("enable", actions)
        self.assertNotIn("disable", actions)
        self.assertEqual(self.post(base+"delete/",{}).status_code,400)
        self.assertEqual(self.post(base+"enable/",{}).status_code,204)
        extra = LiveRoom.objects.create(room_code="02",name="误建")
        self.assertEqual(self.post(f"/api/pm/rooms/{extra.pk}/delete/",{}).status_code,204)
        self.assertFalse(LiveRoom.objects.filter(pk=extra.pk).exists())
        self.assertEqual(self.post(f"/api/pm/rooms/{link.room_id}/disable/",{}).status_code,400)

    def test_reading_void_and_resume_from_confirmed_baseline(self):
        self.authorize("pm.reading")
        project, link = self.project()
        first = record_metric_capture(project_id=project.pk, project_room_id=link.pk, scope_code="ROOM_DAY",
                                      business_date=timezone.localdate(),captured_at=timezone.now(),reading_kind_code="SNAPSHOT",
                                      source_record_key="workbench-fixture",source_version_key="1",gmv="100",gsv="95")
        def submit(row, action, data):
            key = sha256(f"{row.pk}-{action}-{data}".encode()).hexdigest()
            return self.post(f"/api/pm/readings/{row.pk}/{action}/",data,key=key).status_code
        self.assertEqual(submit(first,"confirm",{}),204)
        self.assertEqual(submit(first,"revise",{"correction_reason":"check A","gmv":"120"}),204)
        second = MetricCapture.objects.get(supersedes=first)
        self.assertEqual(submit(second,"void",{"change_reason":"撤回更正"}),204)
        self.assertEqual(submit(first,"revise",{"correction_reason":"check B","gmv":"110"}),204)
        third = MetricCapture.objects.get(supersedes=second)
        self.assertEqual(submit(third,"confirm",{}),204)
        first.refresh_from_db()
        self.assertEqual(first.gmv,100)
        self.assertEqual(third.gsv,95)
        self.assertEqual(submit(first,"revise",{"correction_reason":"late","gmv":"80"}),400)

    def test_signed_user_loses_action_after_revocation(self):
        customer = create_client(name="客户原名",request_key="edit")
        view = GrantRule("pm.client.action.view","ALL")
        self.rules((view,GrantRule("pm.client.action.edit","ALL", fields=(
            FieldRule("pm.client.field.name","HIDDEN",True),))))
        path = f"/api/pm/clients/{customer.pk}/edit/"
        self.assertEqual(self.post(path,{"name":"合规更名","short_name":"越界"}).status_code,403)
        self.assertEqual(self.post(path,{"name":"合规更名"}).status_code,204)
        self.rules((view,))
        self.assertEqual(self.post(path,{"name":"撤权后编辑"}).status_code,403)
        self.assertEqual(Client.objects.get(pk=customer.pk).name,"合规更名")

    def test_hidden_state_cannot_be_inferred_from_actions_or_fields(self):
        project, link = self.project()
        room = LiveRoom.objects.create(room_code="02",name="未绑定的直播间")
        reading = record_metric_capture(project_id=project.pk, project_room_id=link.pk, scope_code="ROOM_DAY",
                 business_date=timezone.localdate(),captured_at=timezone.now(),reading_kind_code="SNAPSHOT",
                 source_record_key="hidden-state",source_version_key="1",gmv="100")
        self.rules((
            GrantRule("pm.client.action.view","ALL"),
            GrantRule("pm.client.action.enable","ALL"), GrantRule("pm.client.action.disable","ALL"),
            GrantRule("pm.room.action.view","ALL"),
            GrantRule("pm.room.action.enable","ALL"), GrantRule("pm.room.action.disable","ALL"),
            GrantRule("pm.reading.action.view","ALL"),
            GrantRule("pm.reading.action.confirm","ALL"),
            GrantRule("pm.reading.action.void","ALL",fields=(FieldRule("pm.reading.field.change_reason","HIDDEN",True),)),
            GrantRule("pm.project_room.action.view","ALL",fields=(FieldRule("pm.project_room.field.status_code","PLAIN"),)),
            GrantRule("pm.project_room.action.end","ALL",fields=tuple(
                FieldRule(f"pm.project_room.field.{key}","HIDDEN",True) for key in ("effective_on","change_reason"))),
        ))
        def visible(slug):
            response = self.client.get(f"/api/pm/{slug}/")
            self.assertEqual(response.status_code,200)
            return response.json()["results"]
        original = {slug:visible(slug) for slug in ("clients","rooms","readings","project-rooms")}
        for rows in original.values():
            for row in rows:
                self.assertFalse(row.get("actions"))
                self.assertFalse(row.get("action_fields"))
        self.assertEqual(self.post(f"/api/pm/clients/{project.client_id}/disable/",{}).status_code,204)
        self.assertEqual(self.post(f"/api/pm/rooms/{room.pk}/disable/",{}).status_code,204)
        self.assertEqual(self.post(f"/api/pm/readings/{reading.pk}/confirm/",{}).status_code,204)
        self.assertEqual(original,{slug:visible(slug) for slug in original})

    def test_project_name_room_and_member_keep_earlier_versions(self):
        self.authorize("pm.project", "pm.project_room", "pm.room", "pm.member")
        project, link = self.project()
        project_url = f"/api/pm/projects/{project.pk}/"
        revised = {"name":"新版名称","expected_revision_no":1,"effective_at":timezone.now().isoformat(),"change_reason":"校对名称"}
        self.assertEqual(self.post(project_url+"edit/",revised).status_code,204)
        self.assertEqual(self.post(project_url+"edit/",revised).status_code,400)
        self.assertEqual(project.versions.get(revision_no=1).project_name_snapshot,"测试项目")
        first_day = link.valid_from
        member = record_project_member(project_id=project.pk, project_room_id=link.pk,
                 employee_id=Employee.objects.create(full_name="测试成员").pk,role_code="HOST",valid_from=first_day)
        second_day = (first_day+timedelta(days=1)).isoformat()
        self.assertEqual(self.post(f"/api/pm/members/{member.pk}/end/",{
            "effective_on":second_day,"change_reason":"离组"}).status_code,204)
        replacement = LiveRoom.objects.create(room_code="02",name="二号房")
        self.assertEqual(self.post(f"/api/pm/project-rooms/{link.pk}/replace/",{
            "replacement_room_id":replacement.pk,"effective_on":second_day,"change_reason":"调换房间"}).status_code,204)
        link.refresh_from_db()
        self.assertEqual(link.valid_to.isoformat(),second_day)
        self.assertEqual(project.room_links.get(room=replacement).valid_from,link.valid_to)

    def test_review_preview_checks_each_plan_department_and_old_snapshots(self):
        """跨部门版本及旧版缺少归属时，当前班次的可读时刻不会自动授权给另一版。"""
        project, link = self.project()
        before = project.versions.get()
        after = ProjectVersion.objects.create(project=project, revision_no=2, effective_from_at=timezone.now(),
            department=self.other, department_name_snapshot=self.other.name,project_name_snapshot=project.name,
            project_status_code=project.status_code,recorded_at=timezone.now())
        start = timezone.now()-timedelta(days=2)
        shift = Shift.objects.create(project_room=link,project_version=before,shift_key="review-scope",shift_code="A",
            business_date=timezone.localdate(start),planned_start_at=start,planned_end_at=start+timedelta(hours=1),last_changed_at=start)
        prior = {"project_version_id":before.pk,"planned_start_at":start.isoformat(),"status_code":"DRAFT"}
        proposed = {**prior,"project_version_id":after.pk}
        change = shift.changes.create(revision_no=2, base_revision_no=1, before_snapshot=prior, after_snapshot=proposed)
        read_keys = ("pending_change_id","planned_start_at","status_code")
        read = GrantRule("pm.shift.action.view","DEPT",fields=tuple(FieldRule("pm.shift.field."+k,"PLAIN") for k in read_keys))
        approve = GrantRule("pm.shift.action.approve","DEPT",fields=tuple(FieldRule("pm.shift.field."+k,can_write=True)
                            for k in ("pending_change_id","review_note")))
        self.rules((read,approve))
        path = f"/api/pm/shifts/{shift.pk}/approve/"
        def preview():
            response = self.client.get(path, {"pending_change_id":change.pk})
            self.assertEqual(response.status_code,200)
            return response.json()
        data = preview()
        self.assertEqual(data["before"], {"planned_start_at":start.isoformat(),"status_code":"DRAFT"})
        self.assertEqual(data["after"], {})
        self.assertNotIn("change_reason", data)
        detail_path = f"/api/pm/shifts/{shift.pk}/"
        self.assertNotIn("sections", self.client.get(detail_path).json())
        del proposed["project_version_id"]
        change.after_snapshot = proposed
        change.save(update_fields=["after_snapshot"])
        self.assertEqual(preview()["after"], {})
        self.rules((GrantRule("pm.shift.action.view","ALL",fields=tuple(FieldRule("pm.shift.field."+k,"PLAIN")
                    for k in ("planned_start_at","pending_change_id"))), approve))
        self.assertEqual(preview()["after"], {"planned_start_at":start.isoformat()})
        section = self.client.get(detail_path).json()["sections"][0]
        self.assertEqual(section["rows"], [{"planned_start_at":start.isoformat()}])

    def test_review_shift_change_requires_matching_pending_request(self):
        self.authorize("pm.shift")
        project, link = self.project()
        start = timezone.now()-timedelta(days=2)
        shift = Shift.objects.create(project_room=link,project_version=project.versions.get(),shift_key="history",
                     shift_code="A",business_date=timezone.localdate(start),planned_start_at=start,
                     planned_end_at=start+timedelta(hours=1),last_changed_at=start)
        shift.participants.create(employee=Employee.objects.create(full_name="当班测试主播"),role_code="HOST")
        url = f"/api/pm/shifts/{shift.pk}/"
        self.assertEqual(self.post(url+"cancel/",{"base_revision_no":1,"change_reason":"历史班次核对"}).status_code,204)
        detail = self.client.get(url).json()
        self.assertEqual(detail["sections"][0]["rows"][0]["status_code"],"CANCELLED")
        key = detail["pending_change_id"]
        for decision in ("approve", "reject"):
            preview = self.client.get(url+decision+"/", {"pending_change_id":key})
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertIn("no-store", {part.strip() for part in preview["Cache-Control"].split(",")})
            data = preview.json()
            self.assertEqual(data["before"]["status_code"], Shift.Status.DRAFT)
            self.assertEqual(data["after"]["status_code"], Shift.Status.CANCELLED)
            self.assertEqual(data["before"]["planned_start_at"],data["after"]["planned_start_at"])
            self.assertEqual((data["pending_change_id"],data["base_revision_no"],data["change_reason"]), (key,1,"历史班次核对"))
            self.assertNotIn("participants", data["before"])
            self.assertNotIn("crew", data["after"])
        target = url+"approve/"
        self.assertEqual(self.client.get(target, {"pending_change_id":key+1}).status_code,409)
        self.assertEqual(self.client.get(target, {"pending_change_id":"9"*128}).status_code,400)
        self.assertEqual(self.client.get(target+"?pending_change_id=1&pending_change_id=1").status_code,400)
        self.assertEqual(self.post(url+"approve/",{"pending_change_id":key+1,"review_note":"通过"}).status_code,400)
        # 可以看班次并签审、但没有待审编号的查看授权时，列表和详情都不能返回待审标识。
        self.rules((
            GrantRule("pm.shift.action.view","ALL",fields=(FieldRule("pm.shift.field.status_code","PLAIN"),)),
            GrantRule("pm.shift.action.approve","ALL",fields=tuple(FieldRule(f"pm.shift.field.{key}","HIDDEN",True)
                      for key in ("pending_change_id","review_note"))),
        ))
        summary = self.client.get("/api/pm/shifts/").json()["results"][0]
        self.assertNotIn("approve",summary.get("actions",[]))
        self.assertNotIn("pending_change_id",summary)
        self.assertNotIn("sections",self.client.get(url).json())
        self.assertEqual(self.client.get(target, {"pending_change_id":key}).status_code,403)
        approve = GrantRule("pm.shift.action.approve","ALL",fields=tuple(FieldRule(f"pm.shift.field.{k}","HIDDEN",True)
                            for k in ("pending_change_id","review_note")))
        read = GrantRule("pm.shift.action.view","ALL",fields=tuple(FieldRule(f"pm.shift.field.{k}","PLAIN")
                         for k in ("pending_change_id","planned_start_at")))
        self.rules((read,))
        self.assertEqual(self.client.get(target, {"pending_change_id":key}).status_code,403)
        self.rules((read, approve))
        limited = self.client.get(target, {"pending_change_id":key}).json()
        self.assertEqual(set(limited), {"pending_change_id","before","after"})
        self.assertEqual(set(limited["before"]), {"planned_start_at"})
        self.assertEqual(set(limited["after"]), {"planned_start_at"})
        self.assertEqual(self.client.get(url+"reject/", {"pending_change_id":key}).status_code,403)
        self.assertEqual(self.post(url+"approve/",{"pending_change_id":key,"review_note":"通过"}).status_code,204)
        self.assertEqual(self.client.get(target, {"pending_change_id":key}).status_code,409)
        shift.refresh_from_db()
        self.assertEqual(shift.status_code,Shift.Status.CANCELLED)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class OperatingMonthActions(TestCase):
    setUpTestData = classmethod(test_operating_rollups.OperatingRollupTests.setUpTestData.__func__)
    setUp = ProjectActionTests.setUp
    authorize = ProjectActionTests.authorize
    post = ProjectActionTests.post
    rules = ProjectActionTests.rules
    manual_metric = test_operating_rollups.OperatingRollupTests.manual_metric
    session = test_operating_rollups.OperatingRollupTests.session
    interval = test_operating_rollups.OperatingRollupTests.interval
    capture = test_operating_rollups.OperatingRollupTests.capture

    def test_recalculation_preserves_monthly_gsv_and_frozen_history(self):
        self.authorize("pm.month_metric")
        original = self.manual_metric()
        live = self.session(self.room1)
        self.interval(live,self.capture("room-rollup",live,"100","5"))
        path = "/api/pm/monthly-metrics/"
        self.assertEqual(self.post(f"{path}{original.pk}/recalculate/",{"change_reason":"核对全月实播"}).status_code,204)
        latest = MonthlyMetric.objects.get(supersedes=original)
        self.assertEqual(latest.final_gsv,original.final_gsv)
        self.assertEqual(latest.total_gmv,100)
        detail = self.client.get(f"{path}{latest.pk}/")
        self.assertEqual(detail.status_code,200)
        self.assertEqual(len(detail.json()["sections"][-1]["rows"]),2)
        self.rules((GrantRule("pm.month_metric.action.view","ALL",fields=(FieldRule("pm.month_metric.field.final_gsv","PLAIN"),)),))
        limited = self.client.get(f"{path}{latest.pk}/")
        self.assertEqual(limited.status_code,200)
        self.assertNotIn("sections",limited.json())


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
                   MBOSS_PAYROLL_ACTIVE_KEY="unit", MBOSS_PAYROLL_KEYS={"unit":b64encode(b"k"*32).decode("ascii")})
class MonthClosingActions(TestCase):
    month = test_month_results.MonthResultTests.month
    next_month = test_month_results.MonthResultTests.next_month
    setUpTestData = classmethod(test_month_results.MonthResultTests.setUpTestData.__func__)
    _project = classmethod(test_month_results.MonthResultTests._project.__func__)
    _settlement = test_month_results.MonthResultTests._settlement
    _result = test_month_results.MonthResultTests._result
    _employee_cost = test_month_results.MonthResultTests._employee_cost
    setUp = ProjectActionTests.setUp
    authorize = ProjectActionTests.authorize
    post = ProjectActionTests.post
    rules = ProjectActionTests.rules

    def test_recalculate_month_adopts_confirmed_correction_and_retains_previous_balance(self):
        self.authorize("pm.month_result")
        cost = self._employee_cost(Employee.objects.create(full_name="月结测试人员"),"20")
        allocation = confirm_labor_allocation_batch(record_labor_allocation_batch(
            batch_code="month-close", period_month=self.month,rule_version="v1",coverage_code="COMPANY",
            sources=[{"employee_month_cost_id":cost.pk,"personnel_group_code":"HOST","basis_note":"按项目归集",
                      "destinations":[{"project_id":self.project.pk,"allocated_amount":"20"}]}]).pk)
        income = self._settlement(recognized_income_amount="100")
        original = confirm_month_result(self._result(allocation_batch_id=allocation.pk,settlement_feedback_ids=[income.pk],
                   complete_cost_components=["BUSINESS_COST","MANAGEMENT_COST"],include_sales_expense=False).pk)
        self._settlement(recognized_income_amount="90",source_version_key="2",supersedes_id=income.pk,correction_reason="财务复核")
        path = "/api/pm/month-results/"
        self.assertEqual(self.post(f"{path}{original.pk}/recalculate/",{"change_reason":"按新版结算"}).status_code,204)
        revised = MonthResult.objects.get(supersedes=original)
        self.assertEqual((original.profit_amount,revised.profit_amount),(80,70))
        detail = self.client.get(f"{path}{revised.pk}/")
        self.assertEqual(detail.status_code,200)
        self.assertEqual(len(detail.json()["sections"][-1]["rows"]),2)
