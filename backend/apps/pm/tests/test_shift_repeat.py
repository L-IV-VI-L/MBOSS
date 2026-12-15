"""通过正式工作台接口验证从已有班次批量创建草稿。"""

from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.core.tests.test_authentication import FAST_HASHERS
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.pm.models import ProjectMember, Shift
from apps.pm.services.scheduling import release_schedule, review_shift_change, revise_shift
from apps.pm.tests import test_workbench_business


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ShiftRepeatTests(TestCase):
    post = test_workbench_business.WorkbenchBusinessTests.post
    rules = test_workbench_business.WorkbenchBusinessTests.rules

    def setUp(self):
        fixture = test_workbench_business.WorkbenchBusinessTests
        fixture.setUp(self)
        project, self.grants, create, first, month, current, dept, position, host = fixture.opening_data(self)
        self.today = date.fromisoformat(current)

        def hire(name):
            return hire_employee(
                full_name=name, hired_on=month,
                assignment=AssignmentDetails(dept, employment_type_code="REGULAR", position_id=position),
            ).employee_id

        second, control = hire("同场主播"), hire("晚班场控")
        staff = [
            {"room_id": project["room_ids"][0], "employee_id": person, "role_code": role}
            for person, role in ((host, "HOST"), (second, "HOST"), (control, "CONTROL"))
        ]
        create("pm/projects", {**project, "host_ids": [host, second], "room_staff": staff})
        self.plan = {
            "project_room_id": first("pm/project-rooms")["id"], "shift_code": "B",
            "host_id": host, "second_host_id": second, "control_id": control,
            "host_share_percent": "40", "second_host_share_percent": "60",
            "business_date": current, "planned_start_at": current+"T22:00:00+08:00",
            "planned_end_at": self.day(1)+"T02:00:00+08:00",
        }
        create("pm/shifts", self.plan)
        self.source = Shift.objects.get()
        self.url = f"/api/pm/shifts/{self.source.pk}/repeat/"

    def day(self, offset):
        return (self.today + timedelta(days=offset)).isoformat()

    def preview(self, first=1, last=3, *, expected=200):
        response = self.client.get(self.url, {"date_from": self.day(first), "date_to": self.day(last)})
        self.assertEqual(response.status_code, expected, response.content)
        if expected == 200:
            return response.json()

    def repeat(self, offsets, expected=204, *, revision=1, key="repeat"):
        data = {"base_revision_no": revision, "dates": [self.day(n) for n in offsets]}
        response = self.post(self.url, data, key=key)
        self.assertEqual(response.status_code, expected, response.content)

    def test_published_overnight_plan_copies_selected_dates_once_as_drafts(self):
        release = release_schedule(
            project_id=self.source.project_room.project_id, release_code="overnight",
            date_from=self.today, date_to=self.today, shift_revisions={self.source.pk: 1},
        )
        with CaptureQueriesContext(connection) as short:
            preview = self.preview(0, 3)
        with CaptureQueriesContext(connection) as month:
            self.assertEqual(len(self.preview(0, 30)["days"]), 31)
        self.assertLessEqual(len(month), len(short) + 2)
        self.assertEqual(preview["base_revision_no"], 1)
        self.assertEqual(len(preview["crew"]), 3)
        self.assertEqual([(day["date"], day["state"]) for day in preview["days"]],
                         [(self.day(n), "OK" if n else "OCCUPIED") for n in range(4)])
        self.assertEqual(Shift.objects.count(), 1)
        self.repeat([1, 3])
        self.repeat([1, 3])
        self.source.refresh_from_db()
        self.assertEqual(self.source.status_code, Shift.Status.PUBLISHED)
        self.assertEqual(release.items.get().shift_id, self.source.pk)
        self.assertEqual(self.source.changes.count(), 1)
        copies = list(Shift.objects.exclude(pk=self.source.pk).order_by("business_date"))
        self.assertEqual([row.business_date.isoformat() for row in copies], [self.day(1), self.day(3)])
        fields = ("role_code", "employee_id", "performance_share", "display_order")
        original = list(self.source.participants.order_by("display_order").values_list(*fields))
        for row, offset in zip(copies, (1, 3)):
            self.assertEqual((row.status_code, row.current_revision_no, row.changes.count()), (Shift.Status.DRAFT, 1, 1))
            self.assertEqual((row.project_room_id, row.shift_code), (self.source.project_room_id, "B"))
            self.assertEqual(row.planned_start_at, self.source.planned_start_at + timedelta(days=offset))
            self.assertEqual(row.planned_end_at, self.source.planned_end_at + timedelta(days=offset))
            self.assertEqual(list(row.participants.order_by("display_order").values_list(*fields)), original)

    def test_rechecks_intervening_conflict_and_overnight_role_expiry_without_partial_writes(self):
        self.assertEqual([day["state"] for day in self.preview()["days"]], ["OK"] * 3)
        # 预览后第二天被抢占，第三天夜班的后半程已无有效场控关系。
        other = {**self.plan, "business_date": self.day(2), "planned_start_at": self.day(2)+"T23:00:00+08:00",
                 "planned_end_at": self.day(3)+"T01:00:00+08:00"}
        self.assertEqual(self.post("/api/pm/shifts/", other, key="other").status_code, 204)
        control = ProjectMember.objects.get(project_room_id=self.source.project_room_id, role_code="CONTROL")
        control.valid_to = self.today + timedelta(days=4)
        control.save(update_fields=["valid_to"])
        self.assertEqual([day["state"] for day in self.preview()["days"]], ["OK", "OCCUPIED", "INELIGIBLE"])
        self.repeat([1, 2], 409, key="occupied")
        self.repeat([1, 3], 409, key="expired")
        self.assertEqual(Shift.objects.count(), 2)
        self.assertFalse(Shift.objects.filter(business_date=self.day(1)).exists())
        employee = self.source.participants.get(role_code="CONTROL").employee
        transfer_assignment(employment_id=employee.latest_employment_id, effective_on=self.today + timedelta(days=1),
                            assignment=AssignmentDetails(self.source.project_room.project.department_id, "新场控", "REGULAR"))
        self.preview(expected=409)
        self.repeat([1], 409, key="review-first")
        self.assertEqual(Shift.objects.count(), 2)

    def test_invalid_windows_stale_pending_and_cancelled_source_cannot_create(self):
        for first, last in ((-1, 0), (2, 1), (1, 32)):
            self.preview(first, last, expected=400)
        for dates in ([], [1, 1], [-1], [1, 32]):
            self.repeat(dates, 400)
        revise_shift(shift_id=self.source.pk, base_revision_no=1,
                     planned_start_at=self.source.planned_start_at + timedelta(minutes=15))
        self.repeat([1], 409)
        with patch("apps.pm.services.scheduling.timezone.localdate", return_value=self.today + timedelta(days=2)):
            pending = revise_shift(shift_id=self.source.pk, base_revision_no=2, cancel=True, reason="临时停播")
        self.preview(expected=400)
        self.repeat([1], 400, revision=2)
        review_shift_change(change_id=pending.pk, approve=False, review_note="待重新确认")
        revise_shift(shift_id=self.source.pk, base_revision_no=2, cancel=True, reason="确认取消")
        self.source.refresh_from_db()
        self.preview(expected=400)
        self.repeat([1], 400, revision=self.source.current_revision_no)
        self.assertEqual(Shift.objects.count(), 1)

    def test_missing_creation_right_or_hidden_source_never_copies_a_partial_crew(self):
        for action in ("pm.shift.action.create", "pm.shift.action.view"):
            self.rules([grant for grant in self.grants if grant.action != action])
            self.preview(expected=403)
            self.repeat([1], 403)
        self.rules([
            replace(grant, fields=tuple(field for field in grant.fields if field.code != "pm.shift.field.control_id"))
            if grant.action == "pm.shift.action.view" else grant for grant in self.grants
        ])
        self.preview(expected=403)
        self.repeat([1], 403)
        self.assertEqual(Shift.objects.count(), 1)
