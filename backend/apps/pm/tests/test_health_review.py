"""通过正式权限和接口验证项目健康灯的提报、换人与版本。"""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import Client as HttpClient, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Employment
from apps.pm.models import LiveRoom, Project, ProjectHealthRequest, ProjectMember, ProjectRoom, Shift
from apps.pm.services.project_lifecycle import revise_project
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .health_review_data import seed_health_browser


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class HealthReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog = get_catalog()
        cls.admin = User.objects.create_superuser("health_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.passwords = seed_health_browser(cls.admin, catalog)
        cls.project = Project.objects.get(project_code="HEALTH-P")
        cls.lead = User.objects.get(username="health_lead")
        cls.manager = User.objects.get(username="health_manager")

    def setUp(self):
        self.base = f"/api/pm/projects/{self.project.pk}/health/"
        self.owner = self.session(self.lead)
        self.reviewer = self.session(self.manager)
        self.form = {"expected_revision_no":1,"proposed_health_code":"YELLOW","health_reason":"有待核对的经营数据"}

    def session(self, user):
        client = HttpClient()
        password = self.passwords.get("MBOSS_E2E_HEALTH_"+user.username.removeprefix("health_").upper()+"_PASSWORD", PASSWORD)
        self.assertEqual(sign_in(client, username=user.username, password=password).status_code, 200)
        return client

    def post(self, client, action, data, key="proposal"):
        return client.post(self.base+action+"/", data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)

    def propose(self):
        response = self.post(self.owner, "propose_health", self.form)
        self.assertEqual(response.status_code, 204, response.content)
        return ProjectHealthRequest.objects.get()

    def test_roles_and_invalid_submission(self):
        self.assertEqual(self.owner.get(self.base).json()["actions"], ["propose_health"])
        self.assertEqual(self.reviewer.get(self.base).json()["actions"], [])
        self.assertEqual(self.post(self.reviewer,"propose_health",self.form).status_code,403)
        for change in ({"health_reason":"  "},{"proposed_health_code":"ORANGE"},{"expected_revision_no":2}):
            self.assertEqual(self.post(self.owner,"propose_health",self.form | change).status_code,400)
        invalid = self.post(self.owner,"propose_health",self.form,key="")
        self.assertEqual(invalid.status_code,400)
        self.assertFalse(ProjectHealthRequest.objects.exists())

    def test_duplicate_pending_reject_resubmit_and_approve(self):
        first = self.propose()
        self.assertEqual(self.post(self.owner,"propose_health",self.form).status_code,204)
        self.assertEqual(self.post(self.owner,"propose_health",self.form,key="other").status_code,400)
        pending = self.reviewer.get(self.base).json()
        self.assertIsNone(pending["project"]["health_code"])
        self.assertEqual(pending["pending"]["health_reason"],self.form["health_reason"])
        self.assertEqual(set(pending["actions"]),{"approve_health","reject_health"})
        data = {"health_request_id":first.pk}
        self.assertEqual(self.post(self.reviewer,"reject_health",data|{"health_review_note":" "}).status_code,400)
        for _ in range(2):
            self.assertEqual(self.post(self.reviewer,"reject_health",data|{"health_review_note":"补齐凭据"}).status_code,204)
        self.assertEqual(self.project.versions.count(),1)
        self.assertEqual(self.post(self.reviewer,"approve_health",data).status_code,400)
        self.assertEqual(self.post(self.owner,"propose_health",self.form|{"proposed_health_code":"RED"},key="resubmit").status_code,204)
        item = ProjectHealthRequest.objects.latest("pk")
        for _ in range(2):
            self.assertEqual(self.post(self.reviewer,"approve_health",{"health_request_id":item.pk}).status_code,204)
        detail = self.owner.get(self.base+"?page_size=1").json()
        self.assertEqual((detail["count"],detail["project"]["health_code"],detail["results"][0]["health_review_status"]),(2,"RED","APPROVED"))
        self.assertEqual(self.owner.get(self.base+"?page_size=1&page=2").json()["results"][0]["health_review_note"],"补齐凭据")
        self.project.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(self.project.current_revision_no,2)
        self.assertEqual(self.project.versions.get(revision_no=1).effective_to_at,item.reviewed_at)
        self.assertEqual(item.applied_version.effective_from_at,item.reviewed_at)
        self.assertEqual(item.review_member.employee.account_id,self.manager.pk)
        self.assertEqual(self.post(self.owner,"propose_health",self.form|{"expected_revision_no":2,"proposed_health_code":"RED"},key="same").status_code,400)

    def test_current_project_manager_only_and_separate_submitter(self):
        item = self.propose()
        data = {"health_request_id":item.pk}
        member = self.project.members.get(role_code="MANAGER")
        lead = self.project.members.get(role_code="PROJECT_LEAD")
        ProjectMember.objects.create(project=self.project,employee_id=lead.employee_id,role_code="MANAGER",
            role_name_snapshot="部门经理",valid_from=lead.valid_from,status_code="CONFIRMED",confirmed_at=timezone.now())
        self.assertEqual(self.post(self.owner,"approve_health",data).status_code,403)
        self.assertEqual(self.post(self.session(self.admin),"approve_health",data).status_code,403)
        member.valid_to = timezone.localdate()
        member.save(update_fields=["valid_to"])
        self.assertEqual(self.reviewer.get(self.base).json()["actions"],[])
        self.assertEqual(self.post(self.reviewer,"approve_health",data).status_code,403)
        member.valid_to = None
        member.save(update_fields=["valid_to"])
        Employment.objects.filter(employee_id=member.employee_id).update(left_on=timezone.localdate()-timedelta(days=1))
        self.assertEqual(self.post(self.reviewer,"approve_health",data).status_code,403)
        item.refresh_from_db()
        self.assertEqual(item.status_code,"PENDING")

    def test_department_peer_without_project_role_and_hidden_reason(self):
        item = self.propose()
        catalog = get_catalog()
        dept = self.project.department
        peer = create_operator(admin=self.admin, catalog=catalog, username="health_peer", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), menus=("pm.project",), rights={"pm.project":"view approve_health"},
            read_fields={"pm.project":{"health_request_id","health_review_status","health_code","proposed_health_code"}})
        client = self.session(peer)
        query = client.get(self.base).json()
        self.assertNotIn("health_reason",query["pending"])
        self.assertNotIn("health_reason",query["results"][0])
        self.assertEqual(query["actions"],[])
        member = self.project.members.get(role_code="MANAGER")
        type(member.employee).objects.filter(pk=member.employee_id).update(account=peer)
        self.assertEqual(client.get(self.base).json()["actions"],[])
        self.assertEqual(self.post(client,"approve_health",{"health_request_id":item.pk}).status_code,403)
        self.assertEqual(self.post(self.reviewer,"approve_health",{"health_request_id":item.pk}).status_code,403)

    def test_previous_effective_light_survives_rejection_and_manager_change(self):
        first = self.propose()
        self.assertEqual(self.post(self.reviewer,"approve_health",{"health_request_id":first.pk}).status_code,204)
        second = {"expected_revision_no":2,"proposed_health_code":"GREEN","health_reason":"已核对平台结果"}
        self.assertEqual(self.post(self.owner,"propose_health",second,key="next").status_code,204)
        current = ProjectHealthRequest.objects.latest("pk")
        data = {"health_request_id":current.pk,"health_review_note":"还需复查"}
        self.assertEqual(self.owner.get(self.base).json()["project"]["health_code"],"YELLOW")
        self.assertEqual(self.post(self.reviewer,"reject_health",data).status_code,204)
        self.assertEqual(self.owner.get(self.base).json()["project"]["health_code"],"YELLOW")
        self.assertEqual(self.project.versions.count(),2)

    def test_approved_light_allows_existing_schedule_and_preserves_its_project_version(self):
        source = self.project.versions.get()
        room = ProjectRoom.objects.create(project=self.project,room=LiveRoom.objects.create(room_code="HL",name="健康灯直播间"),
            valid_from=self.project.starts_on,status_code="CONFIRMED",confirmed_at=timezone.now())
        start = timezone.now()+timedelta(days=1)
        shift = Shift.objects.create(project_room=room,project_version=source,shift_key="HL-A",shift_code="A",
            business_date=timezone.localdate(start),planned_start_at=start,planned_end_at=start+timedelta(hours=2),last_changed_at=timezone.now())
        item = self.propose()
        self.assertEqual(self.post(self.reviewer,"approve_health",{"health_request_id":item.pk}).status_code,204)
        shift.refresh_from_db()
        self.assertEqual(shift.project_version_id,source.pk)
        with self.assertRaises(ValidationError):
            revise_project(project_id=self.project.pk,expected_revision_no=2,effective_at=timezone.now(),name="变更归属样例",change_reason="保护排班")
