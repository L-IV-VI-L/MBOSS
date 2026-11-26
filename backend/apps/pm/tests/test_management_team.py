"""使用正式业务入口核对分管项目、负责人任期、可见范围与历史兼容。"""

from datetime import timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Employment
from apps.org.models import Department
from apps.pm.models import LiveRoom, Project, ProjectMember, ProjectRoom
from apps.pm.services.operations import record_project_member
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .management_team_data import seed_management_browser


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ManagementTeamTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("hierarchy_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.password = seed_management_browser(cls.admin, catalog)["MBOSS_E2E_PROJECT_MANAGER_OPERATOR"]
        cls.a = Project.objects.get(project_code="TEAM-A")
        cls.b = Project.objects.get(project_code="TEAM-B")
        cls.staff = {
            e.employee_no.removeprefix("TEAM-"): e.employee_id
            for e in Employment.objects.filter(employee_no__startswith="TEAM-")
        }
        rights = {"pm.project": "view", "pm.member": "view"}
        create_operator(
            admin=cls.admin,
            catalog=catalog,
            username="hierarchy_reader",
            password=PASSWORD,
            department=cls.a.department,
            department_ids=(cls.a.department_id,),
            menus=tuple(rights),
            rights=rights,
            read_fields={"pm.project": {"id", "name", "project_code"}},
        )

    def setUp(self):
        self.assertEqual(
            sign_in(self.client, username="team_supervisor_test", password=self.password).status_code, 200
        )
        self.today = timezone.localdate()
        self.before = self.today - timedelta(days=3)

    def post(self, url, data, expected):
        result = self.client.post(url, data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=uuid4().hex)
        self.assertIn(result.status_code, expected, result.content)

    def panel(self, project, when=None, client=None, **params):
        if when:
            params["effective_on"] = when.isoformat()
        response = (client or self.client).get(f"/api/pm/projects/{project.pk}/management/", params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def manager(self, person="mgr", expected=(201, 204), start=None):
        self.post(
            "/api/pm/members/",
            {
                "project_id": self.a.pk,
                "employee_id": self.staff[person],
                "role_code": "PROJECT_MANAGER",
                "valid_from": start or self.before,
            },
            expected,
        )

    def roster(self, person, expected=(204,)):
        self.post(
            f"/api/pm/projects/{self.a.pk}/roster/",
            {
                "effective_on": self.today,
                "leader_id": self.staff[person],
                "host_ids": [self.staff["host"]],
                "change_reason": "甲项目负责人交接",
            },
            expected,
        )

    def test_switch_lead_preserves_manager_per_project_and_date(self):
        self.assertIsNone(self.panel(self.a)["manager"])
        self.manager()
        self.roster("next")
        current = self.panel(self.a)
        self.assertEqual(current["count"], 2)
        self.assertEqual(current["manager"]["name"], "分管样例经理")
        self.assertEqual(
            {p["name"]: p["lead"]["name"] for p in current["results"]},
            {"分管甲项目": "甲新负责人", "分管乙项目": "乙负责人"},
        )
        past = self.panel(self.a, self.today - timedelta(days=1))
        self.assertEqual(past["project"]["lead"]["name"], "甲原负责人")
        self.assertEqual(past["manager"], current["manager"])
        self.assertEqual(past["actions"], [])
        self.assertEqual(self.panel(self.b)["project"]["lead"]["name"], "乙负责人")
        self.assertEqual(self.panel(self.b, page_size=1, page=2)["results"][0]["id"], self.b.pk)

    def test_person_cannot_manage_themselves_and_replacement_is_only_for_one_project(self):
        self.manager("first", (400,))
        self.manager()
        self.manager("next", (400,))
        self.roster("mgr", (400,))
        panel = self.panel(self.a)
        url = f"/api/pm/members/{panel['manager_member_id']}/replace/"
        form = {
            "employee_id": self.staff["next"],
            "effective_on": self.today,
            "change_reason": "调整甲项目的分管经理",
        }
        self.post(url, form | {"role_code": "MANAGER"}, (400,))
        self.post(url, form | {"role_code": "PROJECT_MANAGER"}, (204,))
        self.assertEqual(self.panel(self.a)["manager"]["name"], "甲新负责人")
        self.assertEqual(self.panel(self.b)["manager"]["name"], "分管样例经理")
        self.assertEqual(self.panel(self.a, self.before)["manager"]["name"], "分管样例经理")
        self.assertFalse(ProjectMember.objects.filter(project=self.a, role_code="MANAGER").exists())

    def test_hidden_fields_and_out_of_scope_projects(self):
        self.manager()
        other = Department.objects.create(code="TEAM-OTHER", name="其他部门")
        Project.objects.filter(pk=self.b.pk).update(department=other)
        reader = Client()
        self.assertEqual(sign_in(reader, username="hierarchy_reader", password=PASSWORD).status_code, 200)
        data = self.panel(self.a, client=reader)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["id"], self.a.pk)
        self.assertNotIn("lead", data["results"][0])
        self.assertNotIn("lead", data["project"])
        self.assertNotIn("name", data["manager"])
        self.assertEqual(data["actions"], [])
        self.assertIn(reader.get(f"/api/pm/projects/{self.b.pk}/management/").status_code, (403, 404))

    def test_legacy_room_pm_does_not_acquire_project_management(self):
        room = ProjectRoom.objects.create(
            project=self.a,
            room=LiveRoom.objects.create(room_code="TEAM-HISTORY", name="历史直播间"),
            valid_from=self.a.starts_on,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        legacy = ProjectMember.objects.create(
            project=self.a,
            project_room=room,
            employee_id=self.staff["mgr"],
            role_code="PM",
            role_name_snapshot="PM",
            valid_from=self.a.starts_on,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        self.assertIsNone(self.panel(self.a)["manager"])
        self.assertEqual(self.panel(self.a)["project"]["lead"]["name"], "甲原负责人")
        self.assertEqual(self.panel(self.b)["count"], 1)
        data = dict(
            project_id=self.a.pk,
            project_room_id=room.pk,
            employee_id=self.staff["mgr"],
            role_code="PM",
            valid_from=self.a.starts_on,
        )
        self.assertEqual(record_project_member(**data).pk, legacy.pk)
        with self.assertRaises(ValidationError):
            record_project_member(**(data | {"employee_id": self.staff["next"]}))

    def test_known_project_end_limits_manager_term(self):
        stop = self.today + timedelta(days=2)
        Project.objects.filter(pk=self.a.pk).update(ends_on=stop)
        self.manager(start=stop + timedelta(days=1), expected=(400,))
        self.manager()
        self.assertEqual(self.panel(self.a, stop)["manager"]["employee_id"], self.staff["mgr"])
        self.assertIsNone(self.panel(self.a, stop + timedelta(days=1))["manager"])
