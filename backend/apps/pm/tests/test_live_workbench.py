"""从正式入口登记实播和个人归因，验证来源重送、版本确认及部门裁剪。"""
from datetime import timedelta
from decimal import Decimal
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.tests import test_performance_inputs as fixtures
from apps.org.models import Department
from apps.pm.models import LiveSession, LiveParticipant, SessionMetric, PerformanceAttribution
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class LiveWorkbenchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.PerformanceInputTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_superuser("ops_live", PASSWORD, must_change_password=False)
        call_command("publish_workbench", apply=True, enable=True, verbosity=0)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.admin.username).status_code, 200)
        self.token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]

    def post(self, route, data, key, expected=204):
        response = self.client.post("/api/pm/" + route, data, content_type="application/json",
                                    HTTP_X_CSRFTOKEN=self.token, HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(response.status_code, expected, response.content)

    def test_actual_intervals_personal_sources_and_versions(self):
        start = self.start + timedelta(days=1)
        middle, end = start + timedelta(minutes=30), start + timedelta(hours=1)
        session_body = {"project_room_id": self.room.pk, "business_date": start.date().isoformat(),
                        "actual_start_at": start.isoformat(), "actual_end_at": end.isoformat()}
        for _ in range(2):
            self.post("live-sessions/", session_body, "session")
        session = LiveSession.objects.get(business_date=start.date())
        self.post(f"live-sessions/{session.pk}/confirm/", {}, "confirm-session")
        self.post("participants/", {"session_id": session.pk, "member_id": self.room_member.pk,
                  "joined_at": start.isoformat(), "left_at": end.isoformat(), "performance_share": "1"}, "participant")
        person = LiveParticipant.objects.get(session=session)
        self.post(f"participants/{person.pk}/confirm/", {}, "confirm-participant")
        for index, (left, right, gsv, spend) in enumerate(((start, middle, "6000", "2000"), (middle, end, "12000", "6000"))):
            segment = {"session_id": session.pk, "interval_start_at": left.isoformat(),
                       "interval_end_at": right.isoformat(), "gmv": gsv, "ad_spend": spend, "source_reference": f"场次原单-{index}"}
            self.post("live-intervals/", segment, f"metric-{index}")
            metric = SessionMetric.objects.get(session=session, interval_start_at=left)
            self.post(f"live-intervals/{metric.pk}/confirm/", {}, f"confirm-metric-{index}")
            source = {"participant_id": person.pk, "session_metric_id": metric.pk, "personal_gsv": gsv,
                      "personal_ad_spend": spend, "source_reference": f"个人原单-{index}"}
            for _ in range(2):
                self.post("attributions/", source, f"personal-{index}")
            owned = PerformanceAttribution.objects.get(session_metric=metric)
            self.post(f"attributions/{owned.pk}/confirm/", {}, f"confirm-personal-{index}")
        sources = PerformanceAttribution.objects.filter(live_participant=person, status_code="CONFIRMED")
        self.assertEqual(sum(x.attributed_gsv for x in sources) / sum(x.attributed_ad_spend for x in sources), Decimal("2.25"))
        original = sources.order_by("pk").first()
        self.post(f"attributions/{original.pk}/revise/", {"session_metric_id": original.session_metric_id,
                  "personal_gsv": "5800", "correction_reason": "退款原单", "source_reference": "更正回执"}, "correction")
        revision = PerformanceAttribution.objects.get(supersedes=original)
        self.assertEqual(revision.attributed_ad_spend, original.attributed_ad_spend)
        self.assertEqual(revision.status_code, "DRAFT")
        self.post(f"attributions/{revision.pk}/confirm/", {}, "confirm-correction")
        items = self.client.get("/api/pm/attributions/").json()["results"]
        previous = next(r for r in items if r["id"] == original.pk)
        self.assertNotIn("revise", previous["actions"])
        self.assertEqual(next(r for r in items if r["id"] == revision.pk)["correction_reason"], "退款原单")

    def test_department_scope_change_and_revocation(self):
        catalog = get_catalog()
        dept = self.projects[0].department
        staff = User.objects.create_user("ops_reader", PASSWORD, department=dept, must_change_password=False)
        role = create_role(actor=self.admin, catalog=catalog, code="actual_reader", name="实播查看")
        assign_role(actor=self.admin, catalog=catalog, role_id=role.pk, user_id=staff.pk)
        menu = ("pm.live_session.menu.manage",)
        rules = (GrantRule("pm.live_session.action.view", "DEPT", fields=(FieldRule("pm.live_session.field.business_date","PLAIN"),)),)
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, menus=menu, grants=rules)
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(client,staff.username).status_code,200)
        url = "/api/pm/live-sessions/"
        rows = client.get(url).json()["results"]
        self.assertEqual(len(rows),1)
        self.assertNotIn("actual_start_at", rows[0])
        other = Department.objects.create(code="outside_live", name="其他部门")
        staff.department = other
        staff.save(update_fields=("department",))
        self.assertEqual(client.get(url).json()["count"],0)
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, menus=menu, grants=())
        self.assertEqual(client.get(url).status_code,403)
