"""普通场控和运营从排班填报到正式实播的 HTTP 回归。"""
from datetime import timedelta
import json
from django.core.files.uploadedfile import SimpleUploadedFile
from decimal import Decimal
from unittest.mock import patch
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.models import LiveParticipant, LiveSession, PerformanceAttribution, SessionMetric, ShiftRegistration
from apps.pm.services.scheduling import create_shift, release_schedule, revise_shift
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.services.operations import record_project_member
from apps.pm.tests.live_duty_data import seed_live_duty
from apps.pm.tests.test_self_gsv import JPEG, png
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


def seed_registration():
    """用于独立联调。经办人无超级权限，场控只获本人范围。"""
    admin = User.objects.create_superuser("register_admin", PASSWORD, must_change_password=False)
    catalog = get_catalog()
    synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
    day = timezone.localdate() - timedelta(days=1)
    env, members, shifts, _ = seed_live_duty(admin, catalog, day=day, actual=False)
    department = members["first"].project.department
    rights = {"pm.self_gsv": "view review", "pm.live_session": "view create confirm", "pm.shift": "view replace_person",
              "pm.project": "view", "pm.schedule_release": "view create", "hr.employee": "view", "pm.room": "view",
              "pm.participant": "view create confirm", "pm.attribution": "view create confirm",
              "pm.live_interval": "view create confirm", "pm.member": "view", "pm.project_room": "view"}
    other = Department.objects.create(code="other-reg", name="其他运营部")
    for key, scope, access in (("ops", department, rights), ("peer", department, rights),
                               ("outside", other, rights),
                               ("reader", department, {**rights, "pm.attribution": "view"})):
        create_operator(admin=admin, catalog=catalog, username="handover_" + key, password=PASSWORD,
                        department=scope, department_ids=(scope.pk,), rights=access,
                        menus=("pm.self_gsv", "pm.shift", "pm.schedule_release"))
        env["MBOSS_DUTY_" + key.upper() + "_PASSWORD"] = PASSWORD
    create_operator(admin=admin, catalog=catalog, username="handover_checker", password=PASSWORD,
                    department=department, department_ids=(department.pk,), menus=("pm.shift",),
                    rights={"pm.shift":"view approve reject", "pm.project":"view", "pm.project_room":"view",
                            "pm.member":"view", "hr.employee":"view", "pm.room":"view"})
    env["MBOSS_DUTY_CHECKER_PASSWORD"] = PASSWORD
    start = day - timedelta(days=3)
    employee = hire_employee(full_name="接替主播乙", employee_no="TEST-SWAP", hired_on=start,
                             assignment=AssignmentDetails(department.pk, "主播", "REGULAR")).employee
    members["other"] = record_project_member(project_id=members["host"].project_id,
        project_room_id=members["host"].project_room_id, employee_id=employee.pk, role_code="HOST", valid_from=start)
    return env, members, shifts, day


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RegistrationTests(TestCase):
    root = "/api/pm/self-gsv/duty/registrations/"

    @classmethod
    def setUpTestData(cls):
        cls.env, cls.members, cls.shifts, cls.day = seed_registration()

    def setUp(self):
        self.sessions = {}

    def browser(self, who):
        if who not in self.sessions:
            c = Client(enforce_csrf_checks=True)
            response = sign_in(c, "handover_" + who, self.env["MBOSS_DUTY_" + who.upper() + "_PASSWORD"])
            self.assertEqual(response.status_code, 200)
            self.sessions[who] = c
        return self.sessions[who]

    def listing(self, who):
        response = self.browser(who).get(self.root, {"month": self.day.strftime("%Y-%m")})
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.json()["rows"]

    def payload(self, who="first"):
        row, = self.listing(who)
        self.assertTrue(row["can_submit"])
        data = {k: row[k] for k in ("shift_id", "revision", "actual_start", "actual_end", "registration_id")}
        data["entries"] = [{"id": h["id"], "gmv": "5321.06", "ad_spend": "0"} for h in row["hosts"]]
        return data

    def send(self, who, payload, status=204, path=None):
        reply = submit(self.browser(who), path or self.root, payload)
        self.assertEqual(reply.status_code, status, reply.content[:450])

    def decide(self, row, decision="confirm", note="", status=204, who="ops"):
        self.send(who, dict(decision=decision, note=note), status, f"{self.root}{row.pk}/review/")

    def test_submit_return_and_confirm_once(self):
        data = self.payload()
        self.send("first", data)
        self.assertFalse(LiveSession.objects.exists())
        self.send("first", data, 400)
        first = ShiftRegistration.objects.get()
        self.assertEqual(self.listing("first")[0]["status"], "PENDING")
        ops, = (r for r in self.listing("ops") if r["status"] == "PENDING")
        self.assertTrue(ops["can_review"])
        with self.assertRaises(ValidationError):
            revise_shift(shift_id=first.shift_id, base_revision_no=1, cancel=True, reason="已提交")
        self.decide(first, "return", "", 400)
        self.decide(first, "return", "核对消耗")
        row = self.listing("first")[0]
        self.assertEqual((row["note"], row["hosts"][0]["gmv"]), ("核对消耗", "5321.06"))
        self.send("first", data, 400)
        updated = self.payload()
        updated["entries"][0]["ad_spend"] = "1500.01"
        self.send("first", updated)
        self.decide(first, status=400)
        current = ShiftRegistration.objects.get(status="PENDING")
        self.decide(current)
        self.decide(current, status=400)
        self.assertEqual(LiveSession.objects.get().status_code, "CONFIRMED")
        self.assertEqual(LiveParticipant.objects.filter(status_code="CONFIRMED").count(), 2)
        self.assertEqual(SessionMetric.objects.get().gmv, Decimal("5321.06"))
        fact = PerformanceAttribution.objects.get()
        self.assertEqual(fact.status_code, "CONFIRMED")
        self.assertEqual(fact.live_participant.employee_id, self.members["host"].employee_id)
        self.assertEqual(fact.attributed_ad_spend, Decimal("1500.01"))
        self.assertIsNone(fact.attributed_gsv)
        self.assertEqual(self.listing("first")[0]["status"], "CONFIRMED")

    def test_crew_amount_version_and_scope(self):
        data = self.payload()
        self.assertEqual(self.listing("host"), [])
        self.assertEqual(self.listing("review"), [])
        self.assertEqual(self.listing("sub"), [])
        self.assertEqual(self.listing("outside"), [])
        self.assertTrue(self.listing("reader"))
        self.assertFalse(any(row["can_submit"] for row in self.listing("reader")))
        for who in ("next", "host", "review", "reader", "outside"):
            self.send(who, data, 403)
        self.send("first", dict(data, revision=8), 400)
        self.send("first", dict(data, entries=[]), 400)
        self.send("first", dict(data, actual_end=(timezone.now()+timedelta(hours=1)).isoformat()), 400)
        for change in ({"id": 99999}, {"gmv": "1.222"}, {"ad_spend": -1}, {"ad_spend": ""}, {"gmv": 0.5}):
            self.send("first", dict(data, entries=[dict(data["entries"][0], **change)]), 400)
        self.assertFalse(ShiftRegistration.objects.exists())
        self.send("first", data)
        self.decide(ShiftRegistration.objects.get(), who="first", status=403)
        self.decide(ShiftRegistration.objects.get(), who="review", status=403)

    def test_operations_submit_private_proof_and_require_another_reviewer(self):
        """运营可代填，同一人不能确认或退回，业绩和参与人仍按原班次。"""
        from apps.pm.tests.test_operating_ocr import line
        data = self.payload()
        def row_for(who):
            return next(r for r in self.listing(who) if r["shift_id"] == data["shift_id"])
        self.assertTrue(row_for("ops")["can_submit"])
        self.assertTrue(row_for("ops")["on_behalf"])
        self.assertFalse(row_for("first")["on_behalf"])
        def upload(who, preview=False):
            client = self.browser(who)
            token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
            form = {"screenshot": SimpleUploadedFile("原图.png", png(), content_type="image/png")}
            if not preview:
                form["registration"] = json.dumps(data)
            url = self.root + str(data["shift_id"]) + "/recognize/" if preview else self.root
            return client.post(url, form, HTTP_X_CSRFTOKEN=token)
        with patch("apps.pm.services.gsv_ocr_engine.recognize_lines", return_value=[line("GMV:5321.06", 0)]) as ocr:
            for key in ("outside", "reader", "host"):
                self.assertEqual(upload(key, True).status_code, 403)
            ocr.assert_not_called()
            self.assertEqual(upload("ops", True).json()["rows"][0]["value"], "5321.06")
        self.assertEqual(upload("ops").status_code, 204)
        report = ShiftRegistration.objects.get()
        self.assertEqual(report.created_by.username, "handover_ops")
        self.assertEqual(report.control, self.members["first"])
        self.assertFalse(LiveSession.objects.exists())
        self.assertFalse(row_for("ops")["can_review"])
        self.assertTrue(row_for("peer")["can_review"])
        self.assertEqual(row_for("peer")["reporter"], "运营代填")
        url = row_for("ops")["proofs"]["screenshot"]
        for key in ("ops", "peer"):
            self.assertEqual(self.browser(key).get(url).content, png())
        for key in ("first", "next", "host", "outside"):
            self.assertEqual(self.browser(key).get(url).status_code, 403)
        self.decide(report, status=403)
        self.decide(report, "return", "核对", 403)
        self.decide(report, "return", "核对消耗", who="peer")
        self.send("ops", dict(data, registration_id=report.pk))
        current = ShiftRegistration.objects.get(status="PENDING")
        self.assertEqual(current.screenshot_id, report.screenshot_id)
        self.decide(current, who="peer")
        self.assertSetEqual(set(LiveParticipant.objects.values_list("member_id", flat=True)),
                            {self.members["host"].pk, self.members["first"].pk})
        self.assertEqual(PerformanceAttribution.objects.get().live_participant.employee_id,
                         self.members["host"].employee_id)

    def test_installed_operations_and_control_jobs_share_registration_only(self):
        """用内置岗位核对真实权限组合，不能依赖管理员或测试角色的额外授权。"""
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import replace_account_roles
        from apps.rbac.services.job_provisioning import sync_job_roles
        sync_job_roles(apply=True)
        admin = User.objects.get(username="register_admin")
        for key, code in (("ops", "job_operations"), ("peer", "job_operations"), ("first", "job_control"),
                          ("host", "job_host"), ("outside", "job_operations")):
            user = User.objects.get(username="handover_" + key, is_superuser=False)
            role = Role.objects.get(code=code, is_builtin=True)
            replace_account_roles(actor=admin, catalog=get_catalog(), user_id=user.pk, role_ids=[role.pk],
                                  expected_role_ids=list(user.roles.values_list("pk", flat=True)))
        data = self.payload()
        self.assertEqual(self.listing("host"), [])
        self.assertEqual(self.listing("outside"), [])
        self.send("outside", data, 403)
        self.send("ops", data)
        self.send("first", data, 400)
        report = ShiftRegistration.objects.get()
        self.decide(report, status=403)
        self.decide(report, who="peer")
        self.assertEqual(PerformanceAttribution.objects.get().attributed_gmv, Decimal("5321.06"))

    def test_late_failure_rolls_back_all_facts(self):
        self.send("first", self.payload())
        pending = ShiftRegistration.objects.get()
        with patch("apps.pm.services.metrics.confirm_performance_attribution", side_effect=ValidationError("口径变化")) as failure:
            self.decide(pending, status=400)
            failure.assert_called_once()
        self.assertFalse(LiveSession.objects.exists())
        self.assertFalse(SessionMetric.objects.exists())
        self.assertEqual(ShiftRegistration.objects.get().status, "PENDING")

    def test_private_image_original_rejection_and_resubmission(self):
        from apps.pm.models import PersonalGsvImage
        from apps.pm.tests.test_operating_ocr import line
        client = self.browser("first")
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        def upload(blob, path=None):
            data = {"screenshot":SimpleUploadedFile("场次.png", blob, content_type="image/png")}
            if not path:
                data["registration"] = json.dumps(self.payload())
            return client.post(path or self.root, data, HTTP_X_CSRFTOKEN=token)
        with patch("apps.pm.services.gsv_ocr_engine.recognize_lines",
                   return_value=[line("GMV:5321.06",0), line("投放消耗:0元",80)]):
            result = upload(png(), f"{self.root}{self.shifts[0].pk}/recognize/")
            self.assertEqual([r["value"] for r in result.json()["rows"]], ["5321.06", "0"])
        self.assertEqual(upload(b"bad").status_code, 400)
        self.assertFalse(PersonalGsvImage.objects.exists())
        self.assertEqual(upload(png()).status_code, 204)
        url = self.listing("first")[0]["proofs"]["screenshot"]
        for who in ("sub","host","next","review"):
            self.assertEqual(self.browser(who).get(url).status_code, 403)
        original = self.browser("ops").get(url)
        self.assertIn("no-store", original["Cache-Control"])
        self.assertEqual(original.content, png())
        self.decide(ShiftRegistration.objects.get(), "return", "补充凭证")
        self.assertEqual(upload(png(123)).status_code, 204)
        self.decide(ShiftRegistration.objects.get(status="PENDING"))
        after = self.listing("first")[0]["proofs"]["screenshot"]
        self.assertNotEqual(url, after)
        self.assertEqual(self.browser("ops").get(after).content, png(123))
        self.assertEqual(client.get(url).content, png())

    def test_registration_jpeg_trailer_keeps_the_original_and_manual_amount(self):
        """场次专用的微信 JPEG 兼容规则不放宽旧入口或截断图片的校验。"""
        from apps.pm.services.self_gsv import prepare_image
        from apps.pm.tests.test_operating_ocr import line
        tail = bytes([1, 2, 3, 4]) + bytes(4) + bytes(range(160, 176))
        original = JPEG + tail
        def upload(blob):
            return SimpleUploadedFile("直播大屏.jpg", blob, content_type="image/jpeg")
        with self.assertRaises(ValidationError):
            prepare_image(upload(original))
        for broken in (JPEG[:-2] + tail, JPEG + b"extra", JPEG + bytes(24), original[:-1]):
            with self.assertRaises(ValidationError):
                prepare_image(upload(broken), registration=True)
        data = self.payload()
        client = self.browser("first")
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        with patch("apps.pm.services.gsv_ocr_engine.recognize_lines", return_value=[
                line("直播间成交金额", 30), line("¥2,000", 60),
                line("投放消耗（店铺绑定）", 30, 230), line("¥500", 60, 230)]):
            response = client.post(f"{self.root}{data['shift_id']}/recognize/",
                                   {"screenshot": upload(original)}, HTTP_X_CSRFTOKEN=token)
            self.assertEqual([r["value"] for r in response.json()["rows"]], ["2000.00", "500.00"])
        self.assertFalse(ShiftRegistration.objects.exists())
        response = client.post(self.root, {"registration": json.dumps(data), "screenshot": upload(original)},
                               HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 204)
        report = ShiftRegistration.objects.get()
        self.assertEqual(report.entries[0]["gmv"], "5321.06")
        self.assertEqual(report.entries[0]["ad_spend"], "0.00")
        url = self.listing("first")[0]["proofs"]["screenshot"]
        self.assertEqual(self.browser("ops").get(url).content, original)

    def test_two_hosts_use_personal_amounts_not_planned_shares(self):
        start = self.shifts[1].planned_end_at
        shift = create_shift(project_room_id=self.shifts[0].project_room_id, shift_key="two-hosts", shift_code="C",
            business_date=self.day, planned_start_at=start, planned_end_at=start+timedelta(hours=1),
            participants=[dict(employee_id=self.members[key].employee_id, role_code="HOST", performance_share="0.5")
                          for key in ("host", "other")] +
                         [dict(employee_id=self.members["sub"].employee_id, role_code="CONTROL")])
        release_schedule(project_id=self.members["host"].project_id, release_code="two-hosts",
                         date_from=self.day, date_to=self.day, shift_revisions={shift.pk:1})
        data = self.payload("sub")
        self.send("sub", dict(data, entries=data["entries"][:1]*2), 400)
        data["entries"][1].update(gmv="20.01", ad_spend="4.20")
        self.send("sub", data)
        self.decide(ShiftRegistration.objects.get())
        metric = SessionMetric.objects.get()
        self.assertEqual((metric.gmv, metric.ad_spend), (Decimal("5341.07"), Decimal("4.20")))
        self.assertEqual(LiveParticipant.objects.count(), 3)
        self.assertEqual(sorted(PerformanceAttribution.objects.values_list("attributed_gmv", flat=True)),
                         [Decimal("20.01"), Decimal("5321.06")])

    def test_legacy_live_spanning_two_shifts_is_counted_once(self):
        from apps.pm.services.operations import (record_live_session, confirm_live_session,
                                                 record_live_participant, confirm_live_participant)
        a, b = self.shifts
        actual = confirm_live_session(record_live_session(
            project_room_id=a.project_room_id, planned_shift_id=a.pk, session_key="legacy", business_date=self.day,
            actual_start_at=a.planned_start_at, actual_end_at=b.planned_end_at).pk)
        for name, begin, end in (("host", a.planned_start_at, b.planned_end_at),
                                 ("first", a.planned_start_at, a.planned_end_at),
                                 ("next", b.planned_start_at, b.planned_end_at)):
            member = self.members[name]
            confirm_live_participant(record_live_participant(session_id=actual.pk, employee_id=member.employee_id,
                member_id=member.pk, role_code=member.role_code, joined_at=begin, left_at=end).pk)
        row, = self.listing("ops")
        self.assertEqual((row["status"], row["manual"]), ("CONFIRMED", True))
        self.assertFalse(self.listing("next")[0]["can_submit"])

    def test_approved_replacement_rechecks_filled_amount_before_crediting_new_host(self):
        shift = self.shifts[0]
        path = f"/api/pm/shifts/{shift.pk}/"
        data = self.payload()
        self.send("first", data)
        original = ShiftRegistration.objects.get()
        swap = dict(base_revision_no=1, previous_employee_id=self.members["host"].employee_id,
                    host_id=self.members["other"].employee_id, change_reason="临时替播")
        self.send("ops", swap, path=path+"replace-and-publish/")
        self.decide(original, status=400)
        change = shift.changes.get(review_status_code="PENDING")
        self.send("checker", dict(pending_change_id=change.pk, review_note="同意替播"), path=path+"approve/")
        shift.refresh_from_db()
        self.assertEqual((shift.status_code, shift.current_revision_no), ("PUBLISHED", 2))
        self.send("first", data, 400)
        row, = self.listing("first")
        self.assertEqual(row["status"], "RETURNED")
        self.assertEqual((row["hosts"][0]["name"], row["hosts"][0]["gmv"]), ("接替主播乙", "5321.06"))
        self.assertFalse(PerformanceAttribution.objects.exists())
        self.send("first", self.payload())
        self.decide(ShiftRegistration.objects.get(status="PENDING"))
        self.assertEqual(PerformanceAttribution.objects.get().live_participant.employee_id, self.members["other"].employee_id)
        self.assertEqual(shift.release_items.count(), 2)
        self.send("ops", dict(swap, base_revision_no=2, previous_employee_id=swap["host_id"],
                             host_id=swap["previous_employee_id"]), 400, path+"replace-and-publish/")
