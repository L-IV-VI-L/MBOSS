"""人工增减的双人确认、原月份、跨月和真实工资采用。"""
import json
from datetime import date
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.models import PayrollAdjustment
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.payroll import (
    confirm_payroll_gross, create_payroll_batch, payroll_amounts, prepare_payroll, confirm_payroll_adjustment,
    confirm_payroll_net, FeedbackSource, record_tax_feedback,
)
from apps.hr.tests import test_payroll as pay
from apps.hr.tests.manual_adjustment_data import manual_sample
from apps.org.models import Department
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ManualAdjustmentTests(TestCase):
    month, end = pay.PayrollTests.month, pay.PayrollTests.end
    _batch, _prepare = pay.PayrollTests._batch, pay.PayrollTests._prepare
    url = "/api/hr/performance-adjustments/"

    def setUp(self):
        pay.PayrollTests.setUp(self)
        self.admin = User.objects.create_superuser("manual_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        self.item, self.passwords = manual_sample(self.job,self.month,Department.objects.get(code="PAY"),self.admin,catalog)
        self.login("submitter")

    def login(self, key):
        self.assertEqual(sign_in(self.client, "manual_"+key, self.passwords[key]).status_code, 200)

    def post(self, path, data, key="one"):
        return self.client.post(path, json.dumps(data), content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)

    def register(self, amount, key="one"):
        return self.post(self.url, {"result_id":self.item.pk,"amount":amount,"reason":"核对业务单后调整"},key)

    def matching(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_submitter_can_withdraw_but_reviewer_cannot(self):
        """确认权不附带撤销权，撤销后原绩效及理由仍保留。"""
        self.assertEqual(self.register("15").status_code, 204)
        row = PayrollAdjustment.objects.get(manual_result=self.item)
        path = f"{self.url}{row.pk}/"
        self.assertIn("void_draft", self.matching()["results"][0]["actions"])
        self.login("reviewer")
        self.assertNotIn("void_draft", self.matching()["results"][0]["actions"])
        self.assertEqual(self.post(path+"void_draft/", {"reason":"误登"}).status_code, 403)
        self.login("submitter")
        self.assertEqual(self.post(path+"void_draft/", {"reason":"误登"}).status_code, 204)
        self.assertEqual(self.matching(status_code="DRAFT")["count"], 0)
        self.assertEqual(self.matching(status_code="VOID")["results"][0]["actions"], [])
        row.refresh_from_db()
        self.assertEqual((row.status_code, row.void_reason, row.reason), ("VOID", "误登", "核对业务单后调整"))
        self.login("reviewer")
        self.assertEqual(self.post(path+"confirm/",{}).status_code, 400)

    def test_filter_pending_adjustments_before_pagination(self):
        self.assertEqual(self.register("25").status_code, 204)
        self.assertEqual(self.register("-30","next").status_code, 204)
        criteria = {"employee_name":"  " + self.item.employee.full_name[:1] + "  ",
                    "business_month":"2026-11", "status_code":"DRAFT", "page_size":1}
        first = self.matching(**criteria)
        second = self.matching(**criteria, page=2)
        self.assertEqual(first["count"], 2)
        self.assertNotEqual(first["results"][0]["id"], second["results"][0]["id"])
        self.assertEqual(set(first["filter_fields"]), {"business_month","period_month","employee_name","status_code"})
        for params in ({"period_month":"2026-11"}, {"employee_name":"未匹配样例"},
                       {"business_month":"2026-10"}, {"status_code":"CONFIRMED"}):
            self.assertEqual(self.matching(**params)["count"], 0)
        for params in ({"business_month":"0000-01"}, {"period_month":"2026-13"}, {"status_code":"approved"},
                       {"employee_name":" "}, {"employee_name":"人"*129}, {"department":"1"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)
        self.assertEqual(self.client.get(self.url+"?period_month=2026-11&period_month=2026-12").status_code, 400)

    def test_filters_require_plain_fields_across_the_entire_read_scope(self):
        from apps.hr.manual_adjustment_declaration import RESOURCE
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations

        self.assertEqual(self.register("25").status_code, 204)
        other = Department.objects.create(code="ADJ-FILTER",name="调整查询其他部")
        role = Role.objects.get(code="manual_submitter")
        def scoped(scope, departments, name_state):
            return GrantRule(RESOURCE+".action.view",scope,departments,(
                FieldRule(RESOURCE+".field.employee_name",name_state),
                FieldRule(RESOURCE+".field.business_month","PLAIN")))
        replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=role.pk, menus=(),
                               grants=(scoped("DEPT",(),"PLAIN"), scoped("CUSTOM",(other.pk,),"MASKED")))
        self.assertEqual(self.matching(business_month="2026-11")["filter_fields"], ["business_month"])
        for key, value in (("employee_name",self.item.employee.full_name),("period_month","2026-11"),("status_code","DRAFT")):
            self.assertEqual(self.client.get(self.url,{key:value}).status_code, 403)
        replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=role.pk, menus=(),
                               grants=(scoped("CUSTOM",(other.pk,),"PLAIN"),))
        self.assertEqual(self.matching(employee_name=self.item.employee.full_name)["count"], 0)

    def approve(self, row):
        response = self.post(self.url+str(row.pk)+"/confirm/", {})
        self.assertEqual(response.status_code,204,response.content)
        row.refresh_from_db()

    def month_run(self, month, end):
        attendance = record_attendance_month(employee_id=self.job.employee_id,employment_id=self.job.pk,
            period_month=month,source=AttendanceSource("MANUAL","next-"+str(month),"1"),unit_code="DAY",
            required_units="20",credited_units="20",confirm=True)
        batch = create_payroll_batch(batch_code="NEXT-"+str(month),period_month=month,business_period_start=month,business_period_end=end)
        return prepare_payroll(batch_id=batch.pk,employment_id=self.job.pk,attendance_id=attendance.pk)

    def test_register_and_review_have_separate_actors_and_replay_is_safe(self):
        choices = self.client.get(self.url+"results/",{"business_month":"2026-11"})
        self.assertEqual(choices.status_code,200,choices.content)
        self.assertEqual(choices.json()["results"][0]["result_id"],self.item.pk)
        self.assertEqual(self.register("0").status_code,400)
        self.assertEqual(self.register("200").status_code,204)
        self.assertEqual(self.register("200.00").status_code,204)
        self.assertEqual(self.register("201").status_code,400)
        row=PayrollAdjustment.objects.get(manual_result=self.item)
        from django.db import IntegrityError, transaction
        from django.utils import timezone
        with self.assertRaises(IntegrityError), transaction.atomic():
            PayrollAdjustment.objects.filter(pk=row.pk).update(
                status_code="CONFIRMED", confirmed_at=timezone.now(), confirmed_by_id=row.created_by_id)
        listed=self.client.get(self.url).json()["results"][0]
        self.assertIsNone(listed["period_month"])
        self.assertNotIn("confirm",listed["actions"])
        self.assertEqual(self.post(self.url+str(row.pk)+"/confirm/",{}).status_code,400)
        with self.assertRaises(ValidationError):
            confirm_payroll_adjustment(row.pk,actor_id=row.created_by_id)
        self.login("reviewer")
        self.assertEqual(self.register("100","no-create").status_code,403)
        self.approve(row)
        self.approve(row)
        self.assertEqual(row.period_month,self.month)
        self.assertNotEqual(row.created_by_id,row.confirmed_by_id)
        with self.assertRaisesMessage(ValidationError,"原绩效"):
            self._prepare()
        paid = confirm_payroll_gross(self._prepare(performance_ids=[self.item.pk]).pk)
        self.assertEqual(payroll_amounts(paid)["gross_amount"],"5500.00")
        self.assertEqual(paid.lines.filter(adjustment=row).count(),1)

    def confirm_net(self, payroll, social):
        tax = record_tax_feedback(payroll_id=payroll.pk, gross_fingerprint=payroll.gross_fingerprint,
                                  tax_amount="0", source=FeedbackSource("FINANCE", "tax-"+str(payroll.pk), "1"))
        return confirm_payroll_net(payroll.pk, social_input_id=social.pk, tax_input_id=tax.pk)

    def test_approval_after_payroll_skips_confirmed_months_without_changing_the_original(self):
        from apps.hr.services.payroll_inputs import record_social_input, confirm_social_input
        self.assertEqual(self.register("-125.50").status_code,204)
        row=PayrollAdjustment.objects.get(manual_result=self.item)
        original=confirm_payroll_gross(self._prepare(performance_ids=[self.item.pk]).pk)
        original = self.confirm_net(original, self.social)
        before=payroll_amounts(original)
        self.assertEqual(before["net_amount"], "4800.00")
        december=confirm_payroll_gross(self.month_run(self.end,date(2027,1,1)).pk)
        self.login("reviewer")
        self.approve(row)
        self.assertEqual((row.period_month,row.original_payroll_record_id),(date(2027,1,1),original.pk))
        matches = self.matching(business_month="2026-11", period_month="2027-01", status_code="CONFIRMED")
        self.assertEqual([item["id"] for item in matches["results"]], [row.pk])
        self.assertEqual(self.matching(period_month="2026-11")["count"], 0)
        self.assertEqual(self.matching(business_month="2027-01")["count"], 0)
        january=confirm_payroll_gross(self.month_run(date(2027,1,1),date(2027,2,1)).pk)
        line=january.lines.get(adjustment=row)
        self.assertEqual(line.source_snapshot["performance_business_month"],"2026-11-01")
        self.assertEqual(payroll_amounts(january)["gross_amount"],"5874.50")
        social = confirm_social_input(record_social_input(employee_id=self.job.employee_id, period_month=date(2027,1,1),
            source_system_code="FINANCE", source_record_key="social-january", source_version_key="1",
            personal_amount="100.00", employer_amount="200.00").pk)
        january = self.confirm_net(january, social)
        self.assertEqual(payroll_amounts(january)["net_amount"], "5774.50")
        self.assertFalse(december.lines.filter(adjustment=row).exists())
        original.refresh_from_db()
        self.assertEqual(payroll_amounts(original),before)
        self.check_paid_adjustment_source(january, original, row, line)

    def check_paid_adjustment_source(self, paid, original, adjustment, line):
        """同一已发工资分别核验跨月来源、原属部门和两套字段权限。"""
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.hr.manual_adjustment_declaration import RESOURCE
        from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations
        from apps.rbac.models import Role

        url = f"/api/hr/payroll/{paid.pk}/"
        key = "adopted_performance_adjustments"
        dept = Department.objects.get(code="PAY")
        outside = Department.objects.create(code="ADJ-OTHER", name="调整单另一部门")
        actor = create_operator(admin=self.admin, catalog=get_catalog(), username="source_reader", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={"hr.payroll":"view", RESOURCE:"view"}, menus=("hr.payroll",))
        self.assertEqual(sign_in(self.client, actor.username, PASSWORD).status_code, 200)
        source, = self.client.get(url).json()[key]
        self.assertEqual((source["line_no"],source["id"], source["result_id"], source["original_payroll_id"]),
                         (line.line_no, adjustment.pk, self.item.pk, original.pk))
        self.assertEqual((source["business_month"],source["period_month"],source["amount"],source["original_amount"]),
                         ("2026-11-01","2027-01-01","-125.50","300.00"))
        self.assertEqual((source["submitted_by"],source["approved_by"]),("manual_submitter","manual_reviewer"))
        self.assertNotIn(key,self.client.get(f"/api/hr/payroll/{original.pk}/").json())
        role = Role.objects.get(code=actor.username)
        pay = GrantRule("hr.payroll.action.view","CUSTOM",(dept.pk,),(
            FieldRule("hr.payroll.field.payroll_lines","PLAIN"),FieldRule("hr.payroll.field.period_month","PLAIN")))
        limited = (FieldRule(RESOURCE+".field.reason","MASKED"),FieldRule(RESOURCE+".field.period_month","PLAIN"))
        def grants(*rules):
            replace_authorizations(actor=self.admin,catalog=get_catalog(),role_id=role.pk,menus=(),grants=rules)
        grants(pay, GrantRule(RESOURCE+".action.view","CUSTOM",(dept.pk,),limited))
        restricted, = self.client.get(url).json()[key]
        self.assertEqual(restricted,{"line_no":line.line_no,"id":adjustment.pk,"period_month":"2027-01-01","reason":"***"})
        grants(pay, GrantRule(RESOURCE+".action.view","CUSTOM",(outside.pk,),limited))
        self.assertNotIn(key,self.client.get(url).json())
        grants(pay)
        self.assertNotIn(key,self.client.get(url).json())
        grants(GrantRule("hr.payroll.action.view","CUSTOM",(dept.pk,)),
               GrantRule(RESOURCE+".action.view","CUSTOM",(dept.pk,),limited))
        self.assertNotIn(key,self.client.get(url).json())

    def test_other_department_and_masked_review_fields_cannot_approve_or_select_amounts(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.hr.manual_adjustment_declaration import FIELDS, RESOURCE

        self.assertEqual(self.register("75").status_code,204)
        row = PayrollAdjustment.objects.get(manual_result=self.item)
        dept = Department.objects.get(code="PAY")
        other = Department.objects.create(code="OTHER",name="其他部门")
        for name, scope, visible in (("other_review",other,set(FIELDS)),
                                     ("limited_review",dept,set(FIELDS)-{"amount","original_amount"})):
            create_operator(admin=self.admin,catalog=get_catalog(),username=name,password=PASSWORD,
                            department=scope,department_ids=(scope.pk,),menus=(RESOURCE,),
                            rights={RESOURCE:"view create confirm"},read_fields={RESOURCE:visible})
            sign_in(self.client,name,PASSWORD)
            choices=self.client.get(self.url+"results/",{"business_month":"2026-11"})
            self.assertEqual(choices.json()["count"],0)
            self.assertEqual(self.post(self.url+str(row.pk)+"/confirm/",{}).status_code,403)
            self.assertEqual(self.register("25",name).status_code,403)
            rows=self.client.get(self.url).json()["results"]
            if scope == other:
                self.assertEqual(rows,[])
            else:
                self.assertNotIn("amount",rows[0])
                self.assertNotIn("original_amount",rows[0])
                self.assertNotIn("confirm",rows[0]["actions"])
        row.refresh_from_db()
        self.assertIsNone(row.confirmed_at)

    def test_adjustment_approved_after_trial_requires_a_new_trial(self):
        trial=self._prepare(performance_ids=[self.item.pk])
        self.assertEqual(self.register("25").status_code,204)
        self.login("reviewer")
        self.approve(PayrollAdjustment.objects.get(manual_result=self.item))
        with self.assertRaisesMessage(ValidationError,"更正本月试算"):
            confirm_payroll_gross(trial.pk)
        trial.refresh_from_db()
        self.assertIsNone(trial.gross_confirmed_at)
