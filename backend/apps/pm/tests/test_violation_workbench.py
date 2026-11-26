"""班次违规事实按原场次的部门和计划班次回查，次数与等级独立按字段授权。"""

from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.models import LiveSession, Shift
from apps.pm.services.violations import confirm_violation, record_violation
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from . import test_violations as fixtures


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ViolationWorkbenchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.ViolationServicesTests.setUpTestData.__func__(cls)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        cls.admin = User.objects.create_superuser("issue_admin", PASSWORD, must_change_password=False)
        session = cls.session
        cls.shift = Shift.objects.create(
            project_room=session.project_room,
            project_version=session.project_version,
            shift_key="vio-source",
            shift_code="A",
            business_date=session.business_date,
            planned_start_at=session.actual_start_at,
            planned_end_at=session.actual_end_at,
            status_code=Shift.Status.PUBLISHED,
            last_changed_at=timezone.now(),
        )
        LiveSession.objects.filter(pk=session.pk).update(planned_shift=cls.shift)
        cls.issue = confirm_violation(
            record_violation(
                project_id=cls.project.pk,
                session_id=session.pk,
                occurred_at=cls.occurred_at,
                level_code=4,
                source_record_key="edge-notice",
                source_version_key="1",
                occurrence_count=3,
                description="已核实的三次违规",
                action_code="REMOVE_LINK", treatment_note="平台已下链接",
                source_reference="平台原始通知",
            ).pk
        )

    def login(self, name, rights, visible=None):
        dept = self.project.department
        create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username=name,
            password=PASSWORD,
            department=dept,
            department_ids=(dept.pk,),
            rights=rights,
            menus=("pm.violation",),
            read_fields=visible,
        )
        client = Client()
        self.assertEqual(sign_in(client, name, PASSWORD).status_code, 200)
        return client

    def test_visible_facts_preserve_manual_count_and_grade(self):
        client = self.login(
            "read_issues", {"pm.violation": "view", "pm.live_session": "view", "pm.shift": "view"}
        )
        row = client.get("/api/pm/violations/").json()["results"][0]
        self.assertEqual((row["occurrence_count"], row["shift_code"], row["level_code"]), (3, "A", "4"))
        self.assertEqual(row["source_reference"], "平台原始通知")
        self.assertEqual((row["action_code"],row["treatment_note"]), ("REMOVE_LINK","平台已下链接"))
        self.assertEqual(client.get(f"/api/pm/violations/{self.issue.pk}/").json(), row)

    def test_source_grants_and_fact_fields_are_checked_separately(self):
        denied = self.login("no_issue_session", {"pm.violation": "view"})
        self.assertEqual(denied.get("/api/pm/violations/").status_code, 403)
        limited = self.login(
            "limited_issue",
            {"pm.violation": "view", "pm.live_session": "view"},
            {"pm.violation": {"occurrence_count", "level_code", "shift_code"}, "pm.live_session": set()},
        )
        row = limited.get(f"/api/pm/violations/{self.issue.pk}/").json()
        self.assertEqual(row, {"id": self.issue.pk, "occurrence_count": 3, "level_code": "4"})
