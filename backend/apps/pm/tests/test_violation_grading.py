"""多项目同人累计、真实发生时刻、规则快照、越权与独立复核的原单反例。"""
from datetime import timedelta
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.services import violation_grading as grading
from apps.pm.services.violations import confirm_violation
from apps.pm.violations_models import Violation, ViolationRule
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .violation_grading_data import grading_projects, grading_roles, grading_sessions


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class GradingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.projects = grading_projects()
        cls.a, cls.b = grading_sessions(cls.projects, "GRADE-API")
        cls.admin = User.objects.create_superuser("grade_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        for name, projects, acts, config, mask in (
            ("grade_entry", cls.projects, "view create revise review", "view", False),
            ("grade_review", cls.projects, "view review", "view create", False),
            ("grade_limited", [cls.projects[1]], "view create revise review", "view", False),
            ("grade_mask", cls.projects, "view review", "view", True),
        ):
            create_operator(admin=cls.admin, catalog=catalog, username=name, password=PASSWORD, department=projects[0].department,
                department_ids=tuple(p.department_id for p in projects), menus=("pm.violation",),
                rights={"pm.violation":"view", "pm.violation_entry":acts.removeprefix("view "), "pm.violation_rule":config, "pm.participant":"view", "pm.live_session":"view",
                        "pm.shift":"view", "pm.project":"view", "hr.employee":"view"},
                read_fields={"pm.participant":{"session_id","joined_at","left_at","role_code"}} if mask else {})

    def setUp(self):
        self.entry = self.client_for("grade_entry")
        self.reviewer = self.client_for("grade_review")

    def client_for(self, name):
        client = Client()
        self.assertEqual(sign_in(client, name, PASSWORD).status_code, 200)
        return client

    def submit(self, participant, key, *, actor=None, prior=None, **extra):
        data = {"participant_id": participant.pk, "occurred_at":(participant.joined_at+timedelta(minutes=40)).isoformat(),
                "occurrence_count":1, "assessment_point":"商品说明","description":"按本人时段核对平台提醒",
                "action_code":"WARNING","stop_duration_minutes":None,"source_reference":"通知票 "+key, **extra}
        path = f"/api/pm/violations/{prior}/revise/" if prior else "/api/pm/violations/register/"
        return (actor or self.entry).post(path, data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)

    def detail(self, actor, pk):
        return actor.get(f"/api/pm/violations/{pk}/")

    def approve(self, pk, *, client=None, decision="confirm", expected=None):
        client = client or self.reviewer
        basis = self.detail(client, pk).json().get("review_basis") if expected is None else expected
        return client.post(f"/api/pm/violations/{pk}/review/", {"decision":decision,"expected":basis,"review_note":"核对通知和当班人员"},
                           content_type="application/json")

    def test_cross_project_same_person_and_stale_review_replays(self):
        one = self.submit(self.a, "ONE").json()["id"]
        two = self.submit(self.b, "TWO").json()["id"]
        self.assertEqual(self.detail(self.reviewer, two).json()["review_basis"], {"count":1,"level":"1"})
        self.assertIn(self.approve(one, client=self.entry).status_code, (400,403))
        with self.assertRaises(ValidationError):
            confirm_violation(one, actor_id=self.admin.pk)
        self.assertEqual(self.approve(one).status_code, 204)
        self.assertEqual(self.approve(two, expected={"count":1,"level":"1"}).status_code, 400)
        restricted = self.client_for("grade_limited")
        self.assertEqual(self.detail(restricted, one).status_code, 403)
        second = self.detail(restricted, two).json()
        self.assertEqual(second["review_basis"], {"count":2,"level":"2"})
        self.assertNotIn("通知票 ONE", str(second))
        self.assertEqual(self.approve(two, client=restricted).status_code, 204)
        # 核对时累计有所变化，再次发送原始登记表仍返回原单。
        self.assertEqual(self.submit(self.b, "TWO").json()["id"],two)
        self.assertEqual(self.submit(self.b, "TWO", occurrence_count=2).status_code,400)
        original=Violation.objects.get(pk=two)
        self.assertEqual((original.registered_count,original.cumulative_count,original.level_code),(1,2,"2"))
        self.assertEqual((original.parties.get().hr_effect_code, original.parties.get().proposed_deduction_amount),("NONE",None))

    def test_correction_return_and_count_only_confirmed_revisions(self):
        one=self.submit(self.a,"OLD").json()["id"]
        self.assertEqual(self.approve(one).status_code,204)
        rejected=self.submit(self.a,"CHANGE",prior=one,correction_reason="重核提醒",occurrence_count=3).json()["id"]
        self.assertEqual(self.approve(rejected,decision="return").status_code,204)
        two=self.submit(self.b,"NEXT").json()["id"]
        self.assertEqual(self.detail(self.reviewer,two).json()["review_basis"]["count"],2)
        fixed=self.submit(self.a,"FINAL",prior=rejected,correction_reason="核准实际为两次",occurrence_count=2).json()["id"]
        self.assertEqual(self.approve(fixed).status_code,204)
        self.assertEqual(self.detail(self.reviewer,two).json()["review_basis"]["count"],3)
        self.assertEqual(self.detail(self.reviewer,one).json()["cumulative_count"],1)
        self.assertIsNone(self.detail(self.entry,one).json().get("can_revise_violation"))

    def test_frozen_rule_and_boundary_checked_through_configuration(self):
        one=self.submit(self.a,"BOUNDARY",action_code="STOP_STREAM",stop_duration_minutes=4320).json()["id"]
        route="/api/pm/violations/rules/"
        rule=self.reviewer.get(route).json()["versions"][0]
        base=rule.pop("revision_no")
        form={**rule,"base_revision":base,"window_days":1,"boundary_level":"6","change_reason":"更正长期停播分界"}
        self.assertEqual(self.entry.post(route,form,content_type="application/json").status_code,403)
        for _ in range(2):
            self.assertEqual(self.reviewer.post(route,form,content_type="application/json").status_code,204)
        self.assertEqual(self.reviewer.post(route,{**form,"window_days":2},content_type="application/json").status_code,400)
        self.assertEqual(self.reviewer.post(route,{**form,"base_revision":2,"long_stop_days":1},content_type="application/json").status_code,400)
        self.assertEqual(self.approve(one).status_code,204)
        old=self.detail(self.entry,one).json()
        self.assertEqual((old["rule_basis"]["revision_no"],old["level_code"]),(1,"5"))
        new=self.submit(self.b,"NEW-BOUNDARY",action_code="STOP_STREAM",stop_duration_minutes=4320).json()["id"]
        self.assertEqual(self.detail(self.reviewer,new).json()["review_basis"]["level"],"6")
        self.assertEqual(ViolationRule.objects.count(),2)
        original=grading.current_rule()
        self.assertEqual([grading.grade(original,"STOP_STREAM",v,1) for v in (10,1439,1440,4319,4320,4321)],["3","3","5","5","6","6"])

    def test_time_ownership_masking_and_other_assessment(self):
        limited=self.client_for("grade_limited")
        self.assertEqual(self.submit(self.a,"OUT",actor=limited).status_code,403)
        self.assertEqual(self.submit(self.a,"AT-END",occurred_at=self.a.left_at.isoformat()).status_code,400)
        self.assertEqual(self.submit(self.a,"EMPTY",source_reference=" ").status_code,400)
        self.assertEqual(self.submit(self.a,"NEG",action_code="STOP_STREAM",stop_duration_minutes=0).status_code,400)
        one=self.submit(self.a,"A").json()["id"]
        self.assertEqual(self.approve(one).status_code,204)
        other=self.submit(self.b,"B",assessment_point="不同考核点").json()["id"]
        self.assertEqual(self.detail(self.reviewer,other).json()["review_basis"],{"count":1,"level":"1"})
        hidden=self.client_for("grade_mask")
        row=self.detail(hidden,other).json()
        for key in ("participant_label","participant_id","registered_count","cumulative_count","rule_basis","review_basis"):
            self.assertNotIn(key,row)
        self.assertEqual(self.approve(other,client=hidden,expected={"count":1,"level":"1"}).status_code,403)
        opts=limited.get("/api/pm/violations/participants/",{"business_date":self.a.session.business_date.isoformat()})
        self.assertEqual(opts.json()["participants"],[])
        snapshot=Violation.objects.get(pk=one)
        rule=snapshot.grading_rule
        rule.window_days=1
        # 首班跨午夜：累计窗口依据真实发生日，而不是将值误算到上一业务日。
        self.assertEqual(grading.cumulative(rule,self.a.employee_id,"商品说明",snapshot.occurred_at+timedelta(hours=1),1),2)
        self.assertEqual(grading.cumulative(rule,self.a.employee_id,"商品说明",snapshot.occurred_at+timedelta(days=1),1),1)

    def test_employee_with_review_grant_cannot_handle_own_fact(self):
        person=self.a.employee
        person.account=User.objects.get(username="grade_review")
        person.save(update_fields=["account"])
        pk=self.submit(self.a,"OWN").json()["id"]
        self.assertNotIn("review_basis",self.detail(self.reviewer,pk).json())
        for decision in ("confirm","return"):
            self.assertEqual(self.approve(pk,decision=decision,expected={"count":1,"level":"1"}).status_code,400)
        self.assertEqual(Violation.objects.get(pk=pk).status_code,"DRAFT")

    def test_projects_in_one_department_use_one_scope_grant(self):
        project = self.projects[0]
        env = grading_roles(self.admin, get_catalog(), [project, project], "grade_onedept", configure=False)
        client = Client()
        self.assertEqual(sign_in(client, env["MBOSS_E2E_VIO_ENTRY"], env["MBOSS_E2E_VIO_ENTRY_PASSWORD"]).status_code, 200)
        a = client.get("/api/pm/violations/participants/", {"business_date":self.a.session.business_date.isoformat()})
        b = client.get("/api/pm/violations/participants/", {"business_date":self.b.session.business_date.isoformat()})
        self.assertEqual([p["id"] for p in a.json()["participants"]], [self.a.pk])
        self.assertEqual(b.json()["participants"], [])
