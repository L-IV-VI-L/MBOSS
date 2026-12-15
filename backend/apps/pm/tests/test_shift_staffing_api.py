"""正式排班任职复核接口。从普通账号的列表、候选、预览走到重发。"""
from datetime import timedelta

from django.test import TestCase, override_settings

from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, leave_employment, transfer_assignment
from apps.pm.models import ScheduleRelease, Shift
from apps.pm.services.scheduling import revise_shift
from apps.pm.tests import test_workbench_business
from apps.pm.tests.shift_replacement_data import seed_replacement


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ShiftStaffingApiTests(TestCase):
    def setUp(self):
        test_workbench_business.WorkbenchBusinessTests.setUp(self)
        seed_replacement(self.admin, self.catalog)
        self.shift = Shift.objects.get(shift_key="TEST-SHIFT-SWAP")
        self.release = ScheduleRelease.objects.get(release_code="TEST-SHIFT-SWAP")
        self.department = self.shift.project_room.project.department
        self.host = self.shift.participants.get(role_code="HOST").employee
        self.day = self.shift.business_date
        self.path = f"/api/pm/shifts/{self.shift.pk}/staffing-review/"
        self.batch = f"/api/pm/schedule-releases/{self.release.pk}/"
        self.period = {"date_from": self.day.isoformat(), "date_to": self.day.isoformat()}
        self.login()

    def login(self, name="staffing_editor", *, edit=True, company=False, hidden=None):
        rights = {"pm.shift": "view edit" if edit else "view", "pm.project": "view", "pm.project_room": "view",
                  "pm.member": "view", "hr.employee": "view", "hr.department": "view",
                  "pm.schedule_release": "view create republish", "pm.room": "view"}
        reads = {}
        if hidden:
            resource, field = hidden
            reads[resource] = {f.key for f in self.catalog.resources[resource].fields} - {field}
        user = create_operator(
            admin=self.admin, catalog=self.catalog, username=name, password=PASSWORD, department=self.department,
            department_ids=(self.department.pk,), menus=("pm.shift", "pm.schedule_release"), rights=rights,
            company_resources=tuple(rights) if company else (), read_fields=reads,
        )
        self.assertEqual(sign_in(self.client, user.username, PASSWORD).status_code, 200)

    def transfer(self, *, department=None, day=None, position="复核后岗位"):
        transfer_assignment(employment_id=self.host.latest_employment_id, effective_on=day or self.day,
                            assignment=AssignmentDetails((department or self.department).pk, position, "REGULAR"))

    def get(self, path, params=None):
        response = self.client.get(path, params or {})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def post(self, path, data, expected=204):
        response = submit(self.client, path, data)
        self.assertEqual(response.status_code, expected, response.content)

    def flags(self, listing, options):
        row, = self.get("/api/pm/shifts/")["results"]
        params = {**self.period, "project_id": self.shift.project_room.project_id}
        candidate, = self.get(self.batch + "options/", params)["results"]
        for item, value in ((row, listing), (candidate, options)):
            if value:
                self.assertEqual(item["staffing_status"], value)
            else:
                self.assertNotIn("staffing_status", item)
            self.assertNotIn("fingerprint", item)

    def payload(self, preview):
        return {"base_revision_no": preview["base_revision_no"], "fingerprint": preview["fingerprint"],
                "change_reason": "核实班次当日调岗记录"}

    def test_preview_reconfirm_and_republish_preserves_first_release(self):
        self.flags(None, None)
        self.assertEqual(self.get(self.path)["status_code"], "CLEAR")
        self.transfer()
        self.flags("REVIEW_REQUIRED", "REVIEW_REQUIRED")
        preview = self.get(self.path)
        self.assertEqual((preview["base_revision_no"], preview["status_code"]), (1, "REVIEW_REQUIRED"))
        host, = [row for row in preview["participants"] if row["role_code"] == "HOST"]
        self.assertEqual(host["issue_code"], "ASSIGNMENT_CHANGED")
        self.assertEqual(host["before"][0]["position_name"], "主播")
        self.assertEqual(host["after"][0]["position_name"], "复核后岗位")
        self.assertEqual(host["after"][0]["effective_on"], self.day.isoformat())
        self.assertEqual(host["after"][0]["department_name"], self.department.name)
        self.assertNotIn("assignment_id", host["after"][0])
        self.assertNotIn("member_id", host)
        self.assertNotIn("employment_id", host)
        initial = self.release.items.get().published_snapshot
        body = self.payload(preview)
        self.post(self.path, body)
        self.post(self.path, body, 409)
        self.shift.refresh_from_db()
        self.assertEqual((self.shift.status_code, self.shift.current_revision_no), ("DRAFT", 2))
        change = self.shift.changes.get(revision_no=2)
        self.assertEqual(change.reason, body["change_reason"])
        self.assertEqual(change.after_snapshot["staffing_review"]["mode"], "RECONFIRMED")
        self.flags(None, None)
        self.post(self.batch + "republish/", {**self.period, "shift_revisions": [{"id": self.shift.pk, "revision_no": 2}],
                                              "publish_note": "任职复核后重发"})
        self.assertEqual(self.release.items.get().published_snapshot, initial)
        self.assertEqual(ScheduleRelease.objects.get(revision_no=2).items.get().shift_revision_no, 2)

    def test_review_rejects_tampering_another_editor_and_stale_source(self):
        self.transfer(day=self.day - timedelta(days=1))
        body = self.payload(self.get(self.path))
        self.post(self.path, {**body, "participants": []}, 400)
        self.post(self.path, {**body, "change_reason": " "}, 400)
        self.post(self.path, {**body, "base_revision_no": 8}, 409)
        self.post(self.path, {**body, "fingerprint": "0" * 64}, 409)
        self.login("staffing_another")
        self.post(self.path, body, 409)
        second = self.payload(self.get(self.path))
        self.transfer(position="再次变更")
        self.post(self.path, second, 409)
        self.shift.refresh_from_db()
        self.assertEqual((self.shift.current_revision_no, self.shift.status_code), (1, "PUBLISHED"))

    def test_restricted_editor_and_publisher_get_no_hr_details(self):
        self.transfer()
        body = self.payload(self.get(self.path))
        for name, options in (("staffing_reader", {"edit": False}),
                              ("staffing_limited", {"hidden": ("hr.employee", "position_name")}),
                              ("staffing_no_control", {"hidden": ("pm.shift", "control_id")})):
            with self.subTest(name=name):
                self.login(name, **options)
                self.flags(None, "UNAVAILABLE")
                self.assertEqual(self.client.get(self.path).status_code, 403)
                self.post(self.path, body, 403)

    def test_transfer_to_unreadable_department_requires_both_scopes(self):
        self.transfer(department=self.other)
        self.flags(None, "UNAVAILABLE")
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.login("staffing_all", company=True)
        self.flags("REVIEW_REQUIRED", "REVIEW_REQUIRED")
        self.post(self.path, self.payload(self.get(self.path)))

    def test_coverage_gap_cannot_be_signed_and_cancelled_shift_is_releasable(self):
        leave_employment(employment_id=self.host.latest_employment_id, left_on=self.day - timedelta(days=1))
        self.flags(None, "UNAVAILABLE")
        self.login("staffing_all", company=True)
        self.flags("BLOCKED", "BLOCKED")
        preview = self.get(self.path)
        self.assertEqual(preview["status_code"], "BLOCKED")
        self.assertIsNone(preview["fingerprint"])
        self.assertIn("EMPLOYMENT_NOT_COVERED", [p["issue_code"] for p in preview["participants"]])
        self.post(self.path, {**self.payload(preview), "fingerprint": "f" * 64}, 409)
        revise_shift(shift_id=self.shift.pk, base_revision_no=1, cancel=True, reason="取消已离职人员的排班")
        self.flags(None, None)
        self.assertEqual(self.client.get(self.path).status_code, 400)
        self.post(self.batch + "republish/", {**self.period, "shift_revisions": [{"id": self.shift.pk, "revision_no": 2}],
                                              "publish_note": "取消原已发布班次"})
