"""用普通员工的真实 HTTP 会话核对交接读数、复核边界和历史工资来源隔离。"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.models import DutyReading, MonthlyMetric, PerformanceAttribution, PersonalGsvEntry, PersonalGsvImage
from apps.pm.services.operations import confirm_live_participant, record_live_participant
from apps.pm.services.scheduling import create_shift, release_schedule
from apps.pm.tests.live_duty_data import seed_live_duty
from apps.pm.tests.test_self_gsv import png
from apps.hr.services.performance_inputs import assert_performance_input_sources_current
from apps.hr.services.project_pay_review import review_paid_month
from apps.hr.services.project_role_plans import publish
from apps.pm.services.duty_gsv import confirmed
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class LiveDutyTests(TestCase):
    """对相邻的已发布场控班次，按本人起止读数核算，不直接产生 GSV 或工资。"""

    root = "/api/pm/self-gsv/duty/"

    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate()
        admin = User.objects.create_superuser("handover_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.env, cls.members, cls.shifts, cls.actuals = seed_live_duty(admin, catalog, day=cls.day)

    def setUp(self):
        self.sessions = {}

    def client_for(self, who):
        if who not in self.sessions:
            browser = Client(enforce_csrf_checks=True)
            reply = sign_in(browser, self.env["MBOSS_DUTY_PREFIX"] + "_" + who,
                            self.env["MBOSS_DUTY_" + who.upper() + "_PASSWORD"])
            self.assertEqual(reply.status_code, 200)
            self.sessions[who] = browser
        return self.sessions[who]

    def dashboard(self, who, **query):
        response = self.client_for(who).get(self.root, {"month": self.day.strftime("%Y-%m"), **query})
        self.assertEqual(response.status_code, 200, response.content[:350])
        return response.json()

    def key(self, who):
        shift = self.shifts[1 if who == "next" else 0]
        return f"s:{shift.pk}:{self.members[who].pk}"

    def reading(self, who, side, at, amount, *, task_key=None, revision=0, metric="PAY", peer=None, note=None, image=None):
        data = {"task_key": task_key or self.key(who), "side": side, "expected_revision": str(revision),
                "metric": metric, "at": at.isoformat(), "amount": str(amount),
                "screenshot": SimpleUploadedFile("交班模拟.png", image or png(), content_type="image/png")}
        if peer:
            data["peer_key"] = peer
        if note:
            data["note"] = note
        client = self.client_for(who)
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return client.post(self.root + "readings/", data, HTTP_X_CSRFTOKEN=token)

    def saved(self, reply):
        self.assertEqual(reply.status_code, 204, reply.content[:450])

    def ledger(self, who, key=None):
        return next(row for row in self.dashboard(who)["ledger"] if row["key"] == (key or self.key(who)))

    def ack(self, who, event, decision="confirm", note=""):
        return submit(self.client_for(who), f"{self.root}readings/{event['id']}/ack/",
                      {"expected_revision": event["revision"], "decision": decision, **({"note": note} if note else {})})

    def review(self, who, key, participant, row):
        return submit(self.client_for(who), self.root + "review/",
                      {"task_key": key, "participant_id": participant.pk, "start_revision": row["start"]["revision"],
                       "end_revision": row["end"]["revision"]})

    def test_pending_host_shifts_include_only_my_published_today_and_future(self):
        """首页数量与登记页列表一致。跨月可见，昨日、草稿和场控班均不进入待播。"""
        member = self.members["host"]
        extra = {}
        for offset in (35, -1, 1):
            day = self.day + timedelta(days=offset)
            start = datetime.combine(day, time(9), tzinfo=timezone.get_current_timezone())
            shift = create_shift(
                project_room_id=member.project_room_id, shift_key=f"pending-{offset}", shift_code="A",
                business_date=day, planned_start_at=start, planned_end_at=start + timedelta(hours=2),
                participants=[{"employee_id": member.employee_id, "role_code": "HOST"}],
            )
            extra[offset] = shift
            if offset != 1:
                release_schedule(project_id=member.project_id, release_code=f"pending-release-{offset}",
                                 date_from=day, date_to=day, shift_revisions={shift.pk: shift.current_revision_no})
        entry = self.dashboard("host", entry=1)
        self.assertEqual(entry["pending_host_counts"], {"today": 2, "all": 3})
        self.assertNotIn("pending_hosts", entry)
        page = self.dashboard("host", month=extra[35].business_date.strftime("%Y-%m"))
        self.assertEqual(page["today"], self.day.isoformat())
        self.assertEqual([row["shift_id"] for row in page["pending_hosts"]],
                         [self.shifts[0].pk, self.shifts[1].pk, extra[35].pk])
        future = page["pending_hosts"][-1]
        self.assertEqual(set(future), {"key", "shift_id", "shift_code", "project_name", "room_name",
                                       "business_date", "planned_start_at", "planned_end_at"})
        self.assertEqual(future["key"], f"s:{extra[35].pk}:{member.pk}")
        self.assertEqual(future["business_date"], extra[35].business_date.isoformat())
        self.assertEqual({row["shift_id"] for row in page["tasks"]}, {s.pk for s in self.shifts})
        self.assertEqual(page["ledger"], [])

    def test_started_or_incomplete_host_readings_stay_in_tasks_but_leave_pending(self):
        """已登记上播和待补起始读数的班次仍要办理，不再算作待播。"""
        first, second = self.shifts
        self.saved(self.reading("host", "start", first.planned_start_at, 100))
        self.assertEqual(self.dashboard("host", entry=1)["pending_host_counts"], {"today": 1, "all": 1})
        second_key = f"s:{second.pk}:{self.members['host'].pk}"
        self.saved(self.reading("host", "end", second.planned_end_at, 200, task_key=second_key))
        self.assertEqual(self.dashboard("host", entry=1)["pending_host_counts"], {"today": 0, "all": 0})
        page = self.dashboard("host")
        self.assertEqual(page["pending_hosts"], [])
        self.assertEqual({row["shift_id"] for row in page["tasks"]}, {first.pk, second.pk})

    def test_pending_host_preview_before_first_day_respects_role_and_shift_filters(self):
        """未到第一个班次业务日也能预览。场控、审核人和指定班次不附带待播列表。"""
        self.env, self.members, self.shifts, _ = seed_live_duty(
            User.objects.get(username="handover_admin"), get_catalog(),
            day=self.day + timedelta(days=35), prefix="upcoming", actual=False)
        entry = self.dashboard("host", entry=1)
        self.assertTrue(entry["can_register"])
        self.assertEqual(entry["pending_host_counts"], {"today": 0, "all": 2})
        page = self.dashboard("host")
        self.assertEqual(len(page["pending_hosts"]), 2)
        self.assertFalse(page["tasks"])
        self.assertFalse(page["can_register"])
        for who in ("first", "review"):
            self.assertNotIn("pending_host_counts", self.dashboard(who, entry=1))
            self.assertNotIn("pending_hosts", self.dashboard(who))
        shift_id = self.shifts[0].pk
        self.assertNotIn("pending_host_counts", self.dashboard("host", shift_id=shift_id, entry=1))
        linked = self.dashboard("host", shift_id=shift_id)
        self.assertNotIn("pending_hosts", linked)
        self.assertEqual([row["shift_id"] for row in linked["tasks"]], [shift_id])

    def test_missing_temporary_version_does_not_hide_published_shifts_or_pending_ack(self):
        """临时顶班的归属缺失时，原发布版本仍可办理，待核对交接仍可进入。"""
        self.saved(self.reading("first", "end", self.shifts[0].planned_end_at, 1283, peer=self.key("next")))
        with patch("apps.pm.services.duty_tasks.temporary", side_effect=ValidationError("归属缺失")):
            self.assertTrue(self.dashboard("next", entry=1)["pending_ack"])
            self.assertFalse(self.dashboard("next")["temporary"])
            self.assertEqual(len(self.dashboard("host")["pending_hosts"]), 2)

    def test_published_schedule_uses_one_physical_session_without_recording_pay(self):
        today = self.dashboard("first")
        task, = today["tasks"]
        self.assertEqual(task["key"], self.key("first"))
        self.assertIn(self.key("next"), [peer["key"] for peer in task["peers"]])
        a, b = self.shifts
        for who, start, finish, after in (("host", a.planned_start_at, b.planned_end_at, 1600),
                                         ("first", a.planned_start_at, a.planned_end_at, 1283)):
            self.saved(self.reading(who, "start", start, 1000))
            self.saved(self.reading(who, "end", finish, after, peer=self.key("next") if who == "first" else None))
        original = self.ledger("first")["end"]
        receiving = self.ledger("next")["start"]
        self.assertEqual(receiving["id"], original["id"])
        self.assertEqual((original["peer_name"], original["author_name"]), ("场控小王", "场控小李"))
        self.assertEqual((receiving["peer_name"], receiving["author_name"]), ("场控小李", "场控小李"))
        originals = PersonalGsvImage.objects.count()
        repeat = self.reading("first", "end", a.planned_end_at, 1283, peer=self.key("next"))
        self.saved(repeat)
        self.assertEqual(PersonalGsvImage.objects.count(), originals)
        self.assertEqual(self.ledger("first")["end"]["revision"], original["revision"])
        self.assertIn(self.ack("first", original).status_code, (403, 409))
        self.saved(self.ack("next", original))
        self.saved(self.reading("next", "end", b.planned_end_at, 1600))
        for who, expected in (("host", 600), ("first", 283), ("next", 317)):
            row = self.ledger(who)
            self.assertEqual(Decimal(row["delta"]), Decimal(expected))
            self.saved(self.review("review", row["key"], self.actuals[who], row))
            self.assertTrue(self.ledger(who)["reviewed"])
        self.assertFalse(PersonalGsvEntry.objects.exists())
        self.assertFalse(PerformanceAttribution.objects.exists())
        self.assertFalse(MonthlyMetric.objects.exists())

    def test_manager_decision_reaches_pay_and_correction_invalidates_adoption(self):
        """无经营区间时也可从右栏核定真实段；退回、更正、重复确认均不重复计薪。"""
        shift = self.shifts[0]
        right = "PAY_WITH_ANOMALIES"
        self.saved(self.reading("first", "start", shift.planned_start_at, 1364, metric=right))
        self.saved(self.reading("first", "end", shift.planned_end_at, 1664, metric=right))
        data = self.ledger("first")
        self.assertEqual(data["gsv"]["status"], "PENDING_SEGMENT")
        self.saved(self.review("review", data["key"], self.actuals["first"], data))
        candidate = self.dashboard("manager")["manager_queue"][0]["gsv"]
        self.assertEqual(Decimal(candidate["amount"]), Decimal(300))
        self.assertIsNone(candidate["confirmed_amount"])
        path = f"{self.root}reviews/{candidate['review_id']}/gsv/"
        self.assertEqual(submit(self.client_for("first"), path, {"decision": "confirm"}).status_code, 403)
        self.assertEqual(submit(self.client_for("review"), path, {"decision": "confirm"}).status_code, 403)
        admin = User.objects.get(username="handover_admin")
        member, month = self.members["first"], self.day.replace(day=1)
        binding = publish(member, "场控个人确认提成", month, None,
                          {"method":"GSV", "rate":"0.1", "basis":"personal_gsv"}, {"personal_gsv":"300"}, "30", admin.pk)
        with self.assertRaises(ValidationError):
            review_paid_month(binding, member, month)
        self.assertEqual(submit(self.client_for("manager"), path, {"decision":"return"}).status_code, 400)
        self.saved(submit(self.client_for("manager"), path, {"decision":"return", "reason":"核对尾数"}))
        self.assertEqual(self.ledger("first")["gsv"]["reason"], "核对尾数")
        self.assertFalse(confirmed().exists())
        self.saved(self.reading("first", "end", shift.planned_end_at, 1664, metric=right, revision=1, note="已核对尾数及原图"))
        self.saved(self.review("review", data["key"], self.actuals["first"], self.ledger("first")))
        latest = self.dashboard("manager")["manager_queue"][0]["gsv"]
        next_path = f"{self.root}reviews/{latest['review_id']}/gsv/"
        self.assertEqual(submit(self.client_for("manager"), path, {"decision":"confirm"}).status_code, 409)
        self.saved(submit(self.client_for("manager"), next_path, {"decision":"confirm"}))
        self.saved(submit(self.client_for("manager"), next_path, {"decision":"confirm"}))
        self.assertEqual(confirmed().count(), 1)
        self.assertEqual(Decimal(self.dashboard("first")["confirmed_duty_gsv"]), Decimal(300))
        trial = review_paid_month(binding, member, month)
        self.assertEqual(Decimal(trial["amount"]), Decimal(30))
        result = review_paid_month(binding, member, month, version=trial["version"], actor=admin.pk)
        self.assertEqual(result.performance_input.sources.get(metric_code="personal_gsv").duty_decision, confirmed().get())
        assert_performance_input_sources_current(result.performance_input_id)
        self.saved(self.reading("first", "end", shift.planned_end_at, 1665, metric=right, revision=2, note="原图金额更正"))
        self.assertFalse(confirmed().exists())
        with self.assertRaises(ValidationError):
            assert_performance_input_sources_current(result.performance_input_id)
        self.assertEqual(Decimal(self.dashboard("first")["confirmed_duty_gsv"]), Decimal(0))

    def test_correcting_reviewed_shared_reading_reopens_both_staff_reviews(self):
        early, late = self.shifts
        self.saved(self.reading("first", "start", early.planned_start_at, 1000))
        self.saved(self.reading("next", "start", early.planned_end_at, 1283, peer=self.key("first")))
        self.saved(self.reading("next", "end", late.planned_end_at, 1600))
        self.saved(self.ack("first", self.ledger("first")["end"]))
        for person in ("first", "next"):
            row = self.ledger(person)
            self.saved(self.review("review", row["key"], self.actuals[person], row))
            self.assertTrue(self.ledger(person)["reviewed"])
        self.saved(self.reading("next", "start", early.planned_end_at, 1290, peer=self.key("first"),
                                revision=1, note="依据原图更正"))
        for person in ("first", "next"):
            row = self.ledger(person)
            self.assertFalse(row["reviewed"])
            self.assertIsNone(row["delta"])
        self.saved(self.ack("first", self.ledger("first")["end"]))
        for person, expected in (("first", 290), ("next", 310)):
            row = self.ledger(person)
            self.assertEqual(Decimal(row["delta"]), expected)
            self.assertFalse(row["reviewed"])
            self.saved(self.review("review", row["key"], self.actuals[person], row))
        self.assertEqual(DutyReading.objects.filter(point__ending_task__key=self.key("first")).count(), 2)

    def test_peer_dispute_correction_old_revision_and_private_image(self):
        at = self.shifts[0].planned_end_at
        self.saved(self.reading("first", "end", at, 1282, peer=self.key("next")))
        point = self.ledger("next")["start"]
        self.assertTrue(point["can_ack"])
        self.assertIn(self.client_for("sub").get(point["image_url"]).status_code, (403, 404))
        self.assertIn(self.ack("sub", point).status_code, (403, 404))
        self.saved(self.ack("next", point, "dispute", "凭据显示 1283 元"))
        self.assertEqual(self.ledger("first")["end"]["status"], "DISPUTED")
        self.saved(self.reading("first", "end", at, 1283, peer=self.key("next"), revision=1, note="校正末位"))
        revised = self.ledger("next")["start"]
        self.assertEqual((revised["revision"], revised["status"]), (2, "PENDING"))
        self.assertEqual(self.ack("next", point).status_code, 409)
        self.saved(self.ack("next", revised))
        self.assertEqual(self.ledger("first")["end"]["status"], "CONFIRMED")
        self.assertTrue(self.ledger("first")["end"]["history"])
        self.assertEqual(self.client_for("next").get(revised["image_url"]).status_code, 200)

    def test_initial_submissions_from_both_sides_preserve_different_reported_amounts(self):
        # 两人都打开尚未登记的表单；后到的真实报数必须可追溯。
        at = self.shifts[0].planned_end_at
        self.saved(self.reading("first", "end", at, 1283, peer=self.key("next")))
        self.saved(self.reading("next", "start", at, 1364, peer=self.key("first"), image=png(128)))
        other = self.ledger("first")["end"]
        self.assertEqual((other["revision"], other["status"]), (2, "DISPUTED"))
        self.assertEqual(Decimal(other["amount"]), 1364)
        older, = other["history"]
        self.assertEqual(Decimal(older["amount"]), 1283)
        for version, expected_image in ((older, png()), (other, png(128))):
            original = self.client_for("next").get(version["image_url"])
            self.assertEqual(original.status_code, 200)
            self.assertEqual(original.content, expected_image)
        self.saved(self.reading("next", "start", at, 1283, revision=2, note="双方核对同栏后更正"))
        self.saved(self.ack("first", self.ledger("first")["end"]))
        self.assertEqual(self.ledger("next")["start"]["status"], "CONFIRMED")

    def test_substitution_evidence_requires_matching_participant_and_independent_review(self):
        data = self.dashboard("sub")
        self.assertEqual(data["tasks"], [])
        self.assertIn(self.members["sub"].pk, [m["member_id"] for m in data["temporary"]])
        temp = f"t:{self.members['sub'].pk}:{self.day.isoformat()}:{uuid4()}"
        start, end = self.shifts[0].planned_start_at, self.shifts[0].planned_end_at
        self.assertIn(self.reading("first", "start", start, 1000, task_key=temp).status_code, (403, 404))
        self.saved(self.reading("sub", "start", start, 1000, task_key=temp))
        # 临时记录不能牵连同房但已过班的同事；未核准前仍需有效的现场时段。
        outside = self.shifts[1].planned_end_at + timedelta(minutes=30)
        self.assertEqual(self.reading("sub", "end", outside, 1400, task_key=temp,
                                      peer=self.key("next")).status_code, 400)
        self.saved(self.reading("sub", "end", end, 1283, task_key=temp))
        current = self.dashboard("sub")
        self.assertEqual(current["ledger"], [])
        row, = [task for task in current["tasks"] if task["key"] == temp]
        self.assertIn(self.review("review", temp, self.actuals["first"], row).status_code, (400, 403, 409))
        employee = self.members["sub"]
        actual = confirm_live_participant(record_live_participant(session_id=self.actuals["host"].session_id,
            employee_id=employee.employee_id, role_code="CONTROL", member_id=employee.pk,
            joined_at=start, left_at=end).pk)
        self.assertIn(self.review("sub", temp, actual, row).status_code, (403, 404))
        self.saved(self.review("review", temp, actual, row))
        self.assertTrue(self.ledger("sub", temp)["reviewed"])
        self.assertFalse(PersonalGsvEntry.objects.exists())

    def test_mixed_metrics_and_missing_handoff_leave_differences_unresolved(self):
        a = self.shifts[0]
        self.saved(self.reading("first", "start", a.planned_start_at, 1000))
        self.assertIsNone(self.ledger("first")["delta"])
        self.saved(self.reading("first", "end", a.planned_end_at, 1364, metric="PAY_WITH_ANOMALIES"))
        row = self.ledger("first")
        self.assertIsNone(row["delta"])
        self.assertTrue(row["issue"])
        self.assertIn(self.review("review", row["key"], self.actuals["first"], row).status_code, (400, 409))

    def test_reviewer_requires_permission_to_view_the_actual_participant_source(self):
        admin = User.objects.get(username="handover_admin")
        department = self.members["first"].project.department
        create_operator(admin=admin, catalog=get_catalog(), username="handover_limited", password=PASSWORD,
                        department=department, department_ids=(department.pk,), menus=("pm.self_gsv",),
                        rights={"pm.self_gsv": "view review"})
        self.env["MBOSS_DUTY_LIMITED_PASSWORD"] = PASSWORD
        shift = self.shifts[0]
        self.saved(self.reading("first", "start", shift.planned_start_at, 1000))
        self.saved(self.reading("first", "end", shift.planned_end_at, 1283))
        limited = self.dashboard("limited")
        self.assertFalse(any(task["participant_options"] for task in limited["reviews"]))
        row = self.ledger("first")
        reply = self.review("limited", row["key"], self.actuals["first"], row)
        self.assertIn(reply.status_code, (403, 409))
        self.assertFalse(self.ledger("first")["reviewed"])

    def test_unfinished_night_shift_is_in_today_tasks(self):
        # 只发布昨天起跨到今天的本人班次；时间按业务日定位，不能挪到今天的同名班上。
        yesterday = self.day - timedelta(days=1)
        start = datetime.combine(yesterday, time(23), tzinfo=timezone.get_current_timezone())
        night = create_shift(project_room_id=self.shifts[0].project_room_id, shift_key="handover-night", shift_code="E",
            business_date=yesterday, planned_start_at=start, planned_end_at=start + timedelta(hours=2),
            participants=[{"employee_id": self.members["first"].employee_id, "role_code": "CONTROL"}])
        release_schedule(project_id=night.project_room.project_id, release_code="handover-overnight",
                         date_from=yesterday, date_to=yesterday, shift_revisions={night.pk: night.current_revision_no},
                         base_revision_no=0)
        key = f"s:{night.pk}:{self.members['first'].pk}"
        self.saved(self.reading("first", "start", start, 50, task_key=key))
        row = next(r for r in self.dashboard("first")["tasks"] if r["key"] == key)
        self.assertEqual(row["business_date"], yesterday.isoformat())
        self.assertIsNone(row["end"])

    def test_second_shift_after_midnight_is_archived_in_live_sessions_business_month(self):
        # B 班计划归在次月 1 日，但 A、B 所在实播场次的业务日是上月末。
        next_month = self.day.replace(day=1)
        self.day = next_month - timedelta(days=1)
        first_at = datetime.combine(self.day, time(22, 30), tzinfo=timezone.get_current_timezone())
        self.env, self.members, self.shifts, self.actuals = seed_live_duty(
            User.objects.get(username="handover_admin"), get_catalog(), day=self.day, prefix="monthend", first_at=first_at)
        a, b = self.shifts
        self.saved(self.reading("first", "end", a.planned_end_at, 1283, peer=self.key("next")))
        next_ledger = self.dashboard("next", month=next_month.strftime("%Y-%m"))["ledger"]
        second, = next_ledger
        self.saved(self.ack("next", second["start"]))
        self.saved(self.reading("next", "end", b.planned_end_at, 1600))
        second, = self.dashboard("next", month=next_month.strftime("%Y-%m"))["ledger"]
        self.saved(self.review("review", second["key"], self.actuals["next"], second))
        archived = self.ledger("next")
        self.assertTrue(archived["reviewed"])
        self.assertEqual((archived["business_date"], Decimal(archived["delta"])), (self.day.isoformat(), 317))
        self.assertEqual(archived["verified_session_id"], self.actuals["next"].session_id)
        self.assertEqual(archived["verified_participant_id"], self.actuals["next"].pk)
        self.assertEqual(self.dashboard("next", month=next_month.strftime("%Y-%m"))["ledger"], [])
