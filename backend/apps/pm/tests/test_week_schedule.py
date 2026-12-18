"""在正式登录、权限和 MySQL 事务中验证新建时段及按角色排班。"""
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection

from apps.core.tests.test_authentication import FAST_HASHERS
from apps.pm.models import Shift
from apps.pm.schedule_models import ScheduleNotification, ScheduleRelease, ShiftTimeTemplate
from apps.pm.services.duty_tasks import planned, roster
from apps.pm.services.operations import record_live_session
from apps.pm.services.scheduling import review_shift_change, schedule_notification
from apps.pm.tests import test_shift_repeat


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WeekScheduleTests(TestCase):
    fixture = test_shift_repeat.ShiftRepeatTests
    setUp = fixture.setUp
    rules = fixture.rules
    post = fixture.post
    day = fixture.day

    def submit(self, target, expected=200, **data):
        result = self.post("/api/pm/shifts/" + target + "/", {"project_room_id": self.source.project_room_id, **data})
        self.assertEqual(result.status_code, expected, result.content)
        if expected == 200:
            return result.json()

    def template(self, segments=None, name="工作日", expected=200):
        return self.submit("time-templates", expected, name=name,
                           segments=segments or [{"start": "09:00", "end": "12:00"}])

    def apply(self, template, offsets, expected=200):
        return self.submit("time-templates/apply", expected, template_id=template["id"],
                           dates=[self.day(n) for n in offsets])

    def calendar(self, last=5):
        result = self.client.get("/api/pm/shifts/calendar/", {
            "project_room_id": self.source.project_room_id, "date_from": self.day(1), "date_to": self.day(last),
        })
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()["results"]

    def assign(self, ids, version, expected=200, **data):
        return self.submit("crew", expected, items=[dict(id=pk, base_revision_no=version, **data) for pk in ids])

    def published_pair(self):
        self.apply(self.template(), [1, 2])
        ids = [s["id"] for s in self.calendar()]
        self.assign(ids, 1, hosts=[{"employee_id": self.plan["host_id"]}], control_id=self.plan["control_id"])
        result = self.post("/api/pm/schedule-releases/", {
            "project_id": self.source.project_room.project_id, "date_from": self.day(1), "date_to": self.day(2),
            "shift_revisions": [{"id": pk, "revision_no": 2} for pk in ids],
        })
        self.assertEqual(result.status_code, 204)
        return self.calendar()

    def withdraw(self, item, expected=200):
        return self.submit(f"{item['id']}/withdraw-publication", expected, base_revision_no=item["base_revision_no"],
                           release_id=item["withdrawal"]["release_id"], change_reason="撤销误发的排班")

    def test_withdraw_single_shift_keeps_crew_other_shifts_and_snapshot(self):
        first, second = self.published_pair()
        release = ScheduleRelease.objects.get()
        snapshot = release.items.get(shift_id=first["id"]).published_snapshot
        params = dict(release_id=release.pk, trigger_code=ScheduleNotification.Trigger.QUIET_60_MIN,
                      channel_code="fixture", recipient_key="test", scheduled_at=release.published_at)
        notice = schedule_notification(**params)
        members = list(Shift.objects.get(pk=first["id"]).participants.order_by("pk").values())
        self.assertEqual(first["withdrawal"]["mode"], "DIRECT")
        self.assertEqual(self.withdraw(first), {"pending": False})
        self.withdraw(first, 409)
        draft, other = self.calendar()
        self.assertEqual(draft["status_code"], "DRAFT")
        self.assertEqual(draft["base_revision_no"], 3)
        self.assertEqual(draft["crew"], first["crew"])
        self.assertEqual(other, second)
        self.assertFalse(draft["notice_ready"])
        self.assertTrue(draft["removable"])
        self.assertEqual(members, list(Shift.objects.get(pk=first["id"]).participants.order_by("pk").values()))
        self.assertFalse(roster().filter(shift_id=first["id"]).exists())
        self.assertTrue(roster().filter(shift_id=second["id"]).exists())
        self.assertEqual(release.items.get(shift_id=first["id"]).published_snapshot, snapshot)
        notice.refresh_from_db()
        self.assertEqual(notice.status_code, "SUPERSEDED")
        with self.assertRaises(ValidationError):
            schedule_notification(**params)
        history = self.client.get(f"/api/pm/schedule-releases/{release.pk}/").json()["sections"][0]["rows"]
        self.assertEqual(history[0]["release_effect"], "该版已撤销")
        self.assertNotIn("release_effect", history[1])
        result = self.post("/api/pm/schedule-releases/", {
            "project_id": release.project_id, "date_from": self.day(1), "date_to": self.day(1),
            "shift_revisions": [{"id": first["id"], "revision_no": 3}],
        }, key="republish-after-withdrawal")
        self.assertEqual(result.status_code, 204)
        self.assertTrue(self.calendar()[0]["notice_ready"])
        self.withdraw(first, 409)

    def test_withdraw_rechecks_authority_duty_and_live_sessions(self):
        first, second = self.published_pair()
        for action in ("pm.schedule_release.action.republish", "pm.shift.action.cancel"):
            self.rules([g for g in self.grants if g.action != action])
            self.assertNotIn("withdrawal", self.calendar()[0])
            self.withdraw(first, 403)
        self.rules(self.grants)
        planned(roster().filter(shift_id=first["id"]).first()).save()
        shift = Shift.objects.get(pk=second["id"])
        record_live_session(project_room_id=shift.project_room_id, planned_shift_id=shift.pk,
                            session_key="withdraw-live", actual_start_at=shift.planned_start_at)
        self.assertTrue(all("withdrawal" not in s for s in self.calendar()))
        self.withdraw(first, 409)
        self.withdraw(second, 409)
        self.assertEqual(Shift.objects.filter(status_code="PUBLISHED").count(), 2)

    def test_withdraw_historical_shift_waits_for_review_and_rechecks_activity(self):
        first, second = self.published_pair()
        with patch("apps.pm.services.scheduling._shift_age", return_value=2):
            self.assertEqual(self.calendar()[0]["withdrawal"]["mode"], "REVIEW")
            self.assertTrue(self.withdraw(first)["pending"])
            shift = Shift.objects.get(pk=first["id"])
            self.assertEqual(shift.status_code, "PUBLISHED")
            review_shift_change(change_id=shift.changes.get(review_status_code="PENDING").pk, approve=True)
            self.assertEqual(self.calendar()[0]["status_code"], "DRAFT")
            self.assertTrue(self.withdraw(second)["pending"])
            planned(roster().filter(shift_id=second["id"]).first()).save()
            change = Shift.objects.get(pk=second["id"]).changes.get(review_status_code="PENDING")
            with self.assertRaises(ValidationError):
                review_shift_change(change_id=change.pk, approve=True)
            self.assertEqual(self.calendar()[1]["status_code"], "PUBLISHED")

    def test_withdraw_uses_latest_publication_and_respects_rejection_and_deadline(self):
        first, second = self.published_pair()
        result = self.post("/api/pm/schedule-releases/", {
            "project_id": ScheduleRelease.objects.get().project_id,
            "date_from": self.day(1), "date_to": self.day(1),
            "shift_revisions": [{"id": first["id"], "revision_no": first["base_revision_no"]}],
        }, key="new-publication-same-shift")
        self.assertEqual(result.status_code, 204)
        latest = self.calendar()[0]
        self.assertNotEqual(first["withdrawal"]["release_id"], latest["withdrawal"]["release_id"])
        self.withdraw(first, 409)
        with patch("apps.pm.services.scheduling._shift_age", return_value=3):
            self.assertTrue(self.withdraw(latest)["pending"])
            self.assertNotIn("withdrawal", self.calendar()[0])
            self.withdraw(latest, 409)
            shift = Shift.objects.get(pk=first["id"])
            review_shift_change(change_id=shift.changes.get(review_status_code="PENDING").pk, approve=False)
            self.assertEqual(self.calendar()[0]["withdrawal"]["mode"], "REVIEW")
        with patch("apps.pm.services.scheduling._shift_age", return_value=4):
            self.assertNotIn("withdrawal", self.calendar()[0])
            self.withdraw(latest, 409)
        self.assertEqual(self.calendar(), [latest, second])

    def test_direct_slots_without_template_are_editable_and_retries_keep_staff(self):
        data = {"business_date": self.day(2), "segments": [
            {"start": "22:30", "end": "00:15"}, {"start": "07:45", "end": "10:15"},
        ]}
        self.assertEqual(self.submit("time-slots", **data), {"created": 2, "skipped": 0})
        early, late = self.calendar()
        self.assertEqual(early["business_date"], self.day(2))
        self.assertEqual(timezone.localtime(datetime.fromisoformat(late["planned_end_at"])).date().isoformat(), self.day(3))
        for item in (early, late):
            self.assertEqual(item["crew"], [])
            self.assertTrue(item["removable"])
            self.assertIn("HOST", item["choices"])
            self.assertEqual(item["status_code"], "DRAFT")
        self.assign([early["id"]], 1, hosts=[{"employee_id": self.plan["host_id"]}])
        self.assertEqual(self.submit("time-slots", **data), {"created": 0, "skipped": 2})
        self.assertEqual(self.calendar()[0]["crew"][0]["host_id"], self.plan["host_id"])
        self.assertFalse(ShiftTimeTemplate.objects.exists())

    def test_direct_slots_validate_period_scope_and_atomic_conflicts(self):
        # 夹具当天已有 22:00 至次日 02:00 的班次。后一个时段冲突时前一个也必须回滚。
        morning = {"start": "10:00", "end": "11:00"}
        self.submit("time-slots", 409, business_date=self.day(0),
                    segments=[morning, {"start": "21:00", "end": "23:00"}])
        self.submit("time-slots", 409, business_date=self.day(1), segments=[{"start": "01:30", "end": "02:30"}])
        for segments in ([], [{"start": "15:00", "end": "15:00"}],
                         [morning, {"start": "10:45", "end": "11:30"}], [{**morning, "host_id": 1}]):
            self.submit("time-slots", 400, business_date=self.day(1), segments=segments)
        self.submit("time-slots", 400, business_date=self.day(-1), segments=[morning])
        self.rules([g for g in self.grants if g.action != "pm.shift.action.create"])
        self.submit("time-slots", 403, business_date=self.day(1), segments=[morning])
        self.assertEqual(Shift.objects.count(), 1)
        self.assertFalse(ShiftTimeTemplate.objects.exists())

    def test_workweek_independent_roles_and_release(self):
        item = self.template()
        self.assertEqual(item, self.template())
        self.assertEqual(self.apply(item, range(1, 6)), {"created": 5, "skipped": 0})
        with CaptureQueriesContext(connection) as small:
            self.calendar(1)
        with CaptureQueriesContext(connection) as large:
            slots = self.calendar()
        self.assertLessEqual(len(large), len(small) + 3)
        ids = [s["id"] for s in slots]
        self.assertEqual(len(ids), 5)
        self.assertTrue(all(not s["crew"] and s["removable"] for s in slots))
        self.assertEqual(len(slots[0]["choices"]["HOST"]), 2)
        control = self.plan["control_id"]
        first = self.plan["host_id"]
        second = self.plan["second_host_id"]
        self.assertEqual(self.assign(ids, 1, control_id=control)["changed"], 5)
        shift = Shift.objects.get(pk=ids[0])
        original = shift.participants.get().pk

        def publish(version):
            return self.post("/api/pm/schedule-releases/", dict(project_id=shift.project_room.project_id,
                             date_from=self.day(1), date_to=self.day(5),
                             shift_revisions=[{"id": pk, "revision_no": version} for pk in ids]))

        self.assertEqual(publish(2).status_code, 400)
        self.assertEqual(self.assign(ids, 2, hosts=[{"employee_id": first}])["changed"], 5)
        self.assertEqual(shift.participants.get(role_code="CONTROL").pk, original)
        self.assertEqual(self.apply(item, range(1, 6))["skipped"], 5)
        self.assertEqual(len(self.calendar()[0]["crew"]), 2)
        dual = [{"employee_id": first, "share_percent": 60}, {"employee_id": second, "share_percent": 40}]
        self.assertEqual(self.assign(ids, 3, hosts=dual, control_id=None)["changed"], 5)
        self.assertEqual(list(shift.participants.values_list("role_code", flat=True)), ["HOST", "HOST"])
        self.assertEqual(publish(4).status_code, 204)
        self.assertTrue(all(s["notice_ready"] for s in self.calendar()))
        self.assign(ids, 4, 403, control_id=control)

    def test_reject_overlap_and_stale_version_without_partial_write(self):
        self.template([{"start": "10:00", "end": "12:00"}, {"start": "11:00", "end": "13:00"}], expected=400)
        item = self.template([{"start": f"{n:02d}:00", "end": f"{n+1:02d}:00"} for n in range(6, 13)])
        self.assertEqual(self.apply(item, [2])["created"], 7)
        conflict = self.template([{"start": "11:30", "end": "13:30"}], name="有重叠")
        self.apply(conflict, [1, 2], 409)
        self.assertEqual(Shift.objects.count(), 8)
        one, two = [s["id"] for s in self.calendar()[:2]]
        self.assign([two], 1, control_id=self.plan["control_id"])
        self.assign([one, two], 1, 409, hosts=[{"employee_id": self.plan["host_id"]}])
        self.assertFalse(Shift.objects.get(pk=one).participants.exists())
        self.assign([two], 2, control_id=None)
        self.assertFalse(Shift.objects.get(pk=two).participants.exists())
        removed = self.post(f"/api/pm/shifts/{one}/cancel/", {"base_revision_no": 1, "change_reason": "移除空时段"})
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(len(self.calendar()), 6)

    def test_role_permissions_and_cross_midnight(self):
        item = self.template([{"start": "21:30", "end": "00:30"}])
        self.apply(item, [1])
        row = self.calendar()[0]
        end = timezone.localtime(datetime.fromisoformat(row["planned_end_at"]))
        self.assertEqual(end.strftime("%Y-%m-%d %H:%M"), self.day(2) + " 00:30")
        self.rules([replace(g, fields=tuple(f for f in g.fields if f.code != "pm.shift.field.control_id"))
                    if g.action == "pm.shift.action.create" else g for g in self.grants])
        self.assertNotIn("CONTROL", self.calendar()[0]["choices"])
        self.assign([row["id"]], 1, 403, control_id=self.plan["control_id"])
        self.assertEqual(ShiftTimeTemplate.objects.count(), 1)
        self.assertEqual(self.assign([row["id"]], 1, hosts=[{"employee_id": self.plan["host_id"]}])["changed"], 1)
