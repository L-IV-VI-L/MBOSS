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
        detail = self.client.get(f"/api/pm/attributions/{original.pk}/").json()
        self.assertEqual(detail["object_context"]["room_name"], self.room.room.name)
        options = self.client.get("/api/pm/live-intervals/attribution-options/",
            {"session": session.pk, "original": original.pk}).json()["results"]
        self.assertEqual([row["id"] for row in options], [original.session_metric_id])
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
        self.post(f"attributions/{revision.pk}/revise/", {"session_metric_id":revision.session_metric_id,
                  "personal_gmv":"180","correction_reason":"补齐个人成交","source_reference":"成交分配 A"}, "add-personal-gmv")
        supplemented = PerformanceAttribution.objects.get(supersedes=revision)
        self.assertEqual(supplemented.attributed_gmv, Decimal("180"))
        self.assertEqual(supplemented.gsv_source_capture_id, revision.gsv_source_capture_id)

    def cumulative_form(self):
        return {
            "session_id": self.session.pk,
            "interval_start_at": self.start.isoformat(),
            "interval_end_at": self.end.isoformat(),
            "source_reference": {
                "reference": "平台日报原单",
                "series": "店铺甲",
                "since": self.start.isoformat(),
            },
            "gmv": {"opening": "10000", "closing": "22345.60"},
            "ad_spend": {"opening": "380", "closing": "480"},
        }

    def test_cumulative_source_replay_confirmation_and_correction(self):
        data = self.cumulative_form()
        data["source_reference"]["since"] = (self.start - timedelta(microseconds=1)).isoformat()
        route = "live-intervals/cumulative/"
        self.post(route, data, "cumulative")
        self.post(route, data, "cumulative")
        row = SessionMetric.objects.get(session=self.session)
        self.assertEqual((row.gmv, row.ad_spend), (Decimal("12345.60"), Decimal("100")))
        self.assertNotEqual(row.end_capture_id, row.baseline_capture_id)
        same_delta = {**data, "gmv": {"opening": "10001", "closing": "22346.60"}}
        self.post(route, same_delta, "cumulative", 400)
        self.post(f"live-intervals/{row.pk}/confirm/", {}, "confirm")
        detail = self.client.get(f"/api/pm/live-intervals/{row.pk}/").json()
        self.assertEqual(detail["cumulative"]["ad_spend"], {"opening": "380.000000", "closing": "480.000000"})
        correction = {
            "gmv": {"opening": "10000", "closing": "22500"},
            "source_reference": data["source_reference"],
            "correction_reason": "平台重发期末成交",
        }
        self.post(f"live-intervals/{row.pk}/revise/", correction, "revise")
        self.post(f"live-intervals/{row.pk}/revise/", correction, "revise")
        changed = SessionMetric.objects.get(supersedes=row)
        self.assertEqual((changed.gmv, changed.ad_spend), (Decimal("12500"), Decimal("100")))
        self.assertEqual(row.end_capture.gmv, Decimal("22345.60"))
        self.post(f"live-intervals/{changed.pk}/confirm/", {}, "confirm-new")

    def test_invalid_cumulative_pair_never_leaves_half_a_source(self):
        from apps.pm.models import MetricCapture

        data = self.cumulative_form()
        for ix, pair in enumerate(
            (
                {"opening": "100"},
                {"opening": "100", "closing": "99"},
                {"opening": "-1", "closing": "5"},
                {"opening": None, "closing": "10000"},
                {"opening": "1", "closing": True},
            )
        ):
            self.post("live-intervals/cumulative/", {**data, "gmv": pair}, "invalid" + str(ix), 400)
        after = {**data["source_reference"], "since": (self.start + timedelta(minutes=2)).isoformat()}
        self.post("live-intervals/cumulative/", {**data, "source_reference": after}, "after-baseline", 400)
        self.assertFalse(MetricCapture.objects.filter(source_system_code="MBOSS_WORKBENCH_CUMULATIVE").exists())

    def test_cumulative_uses_create_and_field_grants(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        from apps.pm.services.workbench_cumulative import evidence

        data = self.cumulative_form()
        self.post("live-intervals/cumulative/", data, "sample")
        dept = self.room.project.department
        create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username="metric_reader",
            password=PASSWORD,
            department=dept,
            department_ids=(dept.pk,),
            rights={"pm.live_interval": "view"},
            menus=("pm.live_interval",),
            read_fields={"pm.live_interval": {"source_reference", "gmv"}},
        )
        actor = Client()
        self.assertEqual(sign_in(actor, "metric_reader", PASSWORD).status_code, 200)
        row = SessionMetric.objects.get(session=self.session)
        detail = actor.get(f"/api/pm/live-intervals/{row.pk}/").json()
        self.assertNotIn("ad_spend", detail["cumulative"])
        self.assertIn("gmv", detail["cumulative"])
        self.assertIsNone(evidence(row, {"gmv": "PLAIN"}))
        self.assertEqual(
            actor.post("/api/pm/live-intervals/cumulative/", data, content_type="application/json").status_code,
            403,
        )

    def test_recent_lists_surface_new_records_and_preserve_default_order(self):
        start = self.start + timedelta(days=2)
        fields = {"project_room_id": self.room.pk, "business_date": start.date().isoformat(),
                  "actual_start_at": start.isoformat(), "actual_end_at": (start+timedelta(hours=1)).isoformat()}
        self.post("live-sessions/", fields, "recent")
        url = "/api/pm/live-sessions/"
        new = LiveSession.objects.get(business_date=start.date())
        self.assertEqual(self.client.get(url+"?page_size=1&recent=1").json()["results"][0]["id"],new.pk)
        self.assertEqual(self.client.get(url+"?page_size=1").json()["results"][0]["id"],self.session.pk)
        self.assertEqual(self.client.get(url+"?recent=unknown").status_code,400)
        self.assertEqual(self.client.get(url+"?recent=1&recent=1").status_code,400)

    def test_only_writable_metric_can_be_recorded(self):
        catalog = get_catalog()
        dept = self.room.project.department
        actor = User.objects.create_user(
            "only_gmv_writer", PASSWORD, department=dept, must_change_password=False
        )
        role = create_role(actor=self.admin, catalog=catalog, code="gmv_writer", name="成交录入")
        allowed = ("session_id", "interval_start_at", "interval_end_at", "source_reference", "gmv")
        fields = tuple(
            FieldRule("pm.live_interval.field." + name, "HIDDEN", can_write=True) for name in allowed
        )
        replace_authorizations(
            actor=self.admin,
            catalog=catalog,
            role_id=role.pk,
            grants=(
                GrantRule("pm.live_session.action.view", "DEPT"),
                GrantRule("pm.live_interval.action.create", "DEPT", fields=fields),
            ),
        )
        assign_role(actor=self.admin, catalog=catalog, role_id=role.pk, user_id=actor.pk)
        client = Client()
        self.assertEqual(sign_in(client, actor.username, PASSWORD).status_code, 200)
        path = "/api/pm/live-intervals/cumulative/"
        body = self.cumulative_form()
        self.assertEqual(
            client.post(path, body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="over").status_code,
            403,
        )
        del body["ad_spend"]
        data = client.post(path, body, content_type="application/json", HTTP_IDEMPOTENCY_KEY="own")
        self.assertEqual(data.status_code, 204, data.content)
        interval = SessionMetric.objects.get(session=self.session)
        self.assertEqual(interval.gmv, Decimal("12345.60"))
        self.assertIsNone(interval.ad_spend)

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
