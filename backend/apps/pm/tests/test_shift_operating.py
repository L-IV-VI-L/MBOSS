"""对同一业务日、同一直播间的已确认原单核算日报，并逐字段核对可见范围。"""

from datetime import timedelta
from decimal import Decimal
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.models import ConfirmationStatus, LiveSession, SessionMetric, Shift
from apps.pm.services.operations import record_live_session
from apps.pm.services.shift_operating import ratio
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from .shift_operating_data import seed_shift_operating


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ShiftOperatingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("report_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.credentials = seed_shift_operating(cls.admin, catalog)
        cls.anchor = Shift.objects.select_related("project_room__project__department").get(shift_key="REPORT-E")

    def setUp(self):
        self.assertEqual(
            sign_in(
                self.client, "browser_shift_report", self.credentials["MBOSS_E2E_SHIFT_REPORT_PASSWORD"]
            ).status_code,
            200,
        )
        self.url = f"/api/pm/shifts/{self.anchor.pk}/operating-day/"

    def report(self, client=None):
        response = (client or self.client).get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_five_shifts_day_ratio_uses_totals_not_mean(self):
        data = self.report()
        self.assertEqual(data["business_date"], "2026-11-11")
        self.assertEqual(data["project_room_id"], self.anchor.project_room_id)
        rows = data["results"]
        self.assertEqual([r["shift_code"] for r in rows], list("ABCDE"))
        self.assertEqual([r["roi"] for r in rows], ["5.00", "0.00", None, "2.00", "123.46"])
        self.assertEqual([r["state"] for r in rows], ["已确认"] * 5)
        self.assertEqual(rows[-1]["hourly_gmv"], "12345.60")
        result = data["day_total"]
        self.assertEqual(
            (Decimal(result["gmv"]), Decimal(result["ad_spend"]), Decimal(result["seconds"])),
            (Decimal("13645.60"), Decimal("450"), Decimal("18000")),
        )
        self.assertEqual((result["roi"], result["hourly_gmv"]), ("30.32", "2729.12"))
        self.assertEqual(ratio(Decimal("1.005"), Decimal("1")), "1.01")

    def test_incomplete_coverage_withholds_totals_and_preserves_other_shifts(self):
        SessionMetric.objects.filter(session__session_key="REPORT-D").update(
            status_code=ConfirmationStatus.DRAFT, confirmed_at=None
        )
        data = self.report()
        row = data["results"][3]
        self.assertEqual(row["state"], "经营区间待核对")
        self.assertIsNone(row["gmv"])
        self.assertIsNone(row["roi"])
        self.assertIsNone(data["day_total"]["roi"])
        self.assertEqual(data["results"][-1]["roi"], "123.46")

    def test_unassigned_session_and_overlap_prevent_complete_day(self):
        e = LiveSession.objects.get(session_key="REPORT-E")
        LiveSession.objects.filter(pk=e.pk).update(actual_start_at=e.actual_start_at - timedelta(minutes=3))
        self.assertIsNone(self.report()["day_total"]["seconds"])
        LiveSession.objects.filter(pk=e.pk).update(actual_start_at=e.actual_start_at)
        record_live_session(
            project_room_id=e.project_room_id,
            session_key="REPORT-ORPHAN",
            actual_start_at=e.actual_end_at,
            actual_end_at=e.actual_end_at + timedelta(hours=1),
            business_date=e.business_date,
        )
        data = self.report()
        self.assertTrue(all(r["state"] == "已确认" for r in data["results"]))
        self.assertIsNone(data["day_total"]["roi"])

    def test_workbench_cumulative_confirmation_updates_fifth_shift_and_day(self):
        from apps.pm.services.operations import confirm_live_session

        previous = LiveSession.objects.get(session_key="REPORT-E")
        start = previous.actual_end_at
        end = start + timedelta(hours=1)
        session = confirm_live_session(
            record_live_session(
                project_room_id=previous.project_room_id,
                planned_shift_id=self.anchor.pk,
                session_key="REPORT-E-EXTRA",
                actual_start_at=start,
                actual_end_at=end,
                business_date=previous.business_date,
            ).pk
        )
        writer = Client()
        self.assertEqual(sign_in(writer, self.admin.username, PASSWORD).status_code, 200)
        form = {
            "session_id": session.pk,
            "interval_start_at": start.isoformat(),
            "interval_end_at": end.isoformat(),
            "source_reference": {
                "series": "直播账号乙",
                "since": previous.actual_start_at.isoformat(),
                "reference": "两端原单",
            },
            "gmv": {"opening": "250", "closing": "650"},
            "ad_spend": {"opening": "65", "closing": "85"},
        }
        response = writer.post(
            "/api/pm/live-intervals/cumulative/",
            form,
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY="extra",
        )
        self.assertEqual(response.status_code, 204, response.content)
        self.assertIsNone(self.report()["day_total"]["roi"])
        interval = SessionMetric.objects.get(session=session)
        response = writer.post(
            f"/api/pm/live-intervals/{interval.pk}/confirm/", {}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 204, response.content)
        data = self.report()
        self.assertEqual(data["results"][-1]["roi"], "106.21")
        self.assertEqual(data["day_total"]["roi"], "29.88")

    def test_other_business_date_is_independent_and_post_is_denied(self):
        e = LiveSession.objects.get(session_key="REPORT-E")
        record_live_session(
            project_room_id=e.project_room_id,
            session_key="REPORT-NEXT",
            actual_start_at=e.actual_start_at + timedelta(days=1),
            actual_end_at=e.actual_end_at + timedelta(days=1),
            business_date=e.business_date + timedelta(days=1),
        )
        self.assertEqual(self.report()["day_total"]["roi"], "30.32")
        self.assertIn(self.client.post(self.url).status_code, (403, 405))

    def test_derived_fields_follow_original_amount_permissions(self):
        dept = self.anchor.project_room.project.department
        create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username="report_gmv_only",
            password=PASSWORD,
            department=dept,
            department_ids=(dept.pk,),
            menus=("pm.shift",),
            rights={"pm.shift": "view", "pm.live_session": "view", "pm.live_interval": "view"},
            read_fields={
                "pm.live_interval": {"session_id", "interval_start_at", "interval_end_at", "status_code", "gmv"}
            },
        )
        client = Client()
        self.assertEqual(sign_in(client, "report_gmv_only", PASSWORD).status_code, 200)
        data = self.report(client)
        for row in [*data["results"], data["day_total"]]:
            self.assertIn("hourly_gmv", row)
            self.assertNotIn("roi", row)
            self.assertNotIn("ad_spend", row)

    def test_only_assigned_shift_visible_without_day_total(self):
        from apps.hr.models import Employee
        from apps.pm.models import ShiftParticipant
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import FieldRule, GrantRule, replace_authorizations

        actor = User.objects.get(username="browser_shift_report")
        employee = Employee.objects.create(full_name="日报场控", account=actor)
        ShiftParticipant.objects.create(employee=employee, shift=self.anchor, role_code="CONTROL")
        role = Role.objects.get(code=actor.username)
        catalog = get_catalog()
        grants = []
        for code in ("pm.shift", "pm.live_session", "pm.live_interval"):
            fields = tuple(
                FieldRule(code + ".field." + field.key, "PLAIN")
                for field in catalog.resources[code].fields
                if field.needs_permission
            )
            grants.append(GrantRule(code + ".action.view", "SELF", fields=fields))
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, grants=tuple(grants))
        data = self.report()
        self.assertIsNone(data["day_total"])
        self.assertEqual([(row["shift_code"], row["roi"]) for row in data["results"]], [("E", "123.46")])
        peer = Shift.objects.get(shift_key="REPORT-A")
        self.assertEqual(self.client.get(f"/api/pm/shifts/{peer.pk}/operating-day/").status_code, 403)
