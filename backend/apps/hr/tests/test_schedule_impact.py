"""验证员工档案跨品牌排班核对与任用证据边界。"""

import re
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.hr.services.schedule_impact import list_employee_schedule_impact
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom
from apps.pm.schedule_models import Shift, ShiftChange
from apps.pm.services.operations import record_project_member
from apps.pm.services.scheduling import create_shift, get_shift_staffing_reviews, release_schedule


class EmployeeScheduleImpactTests(TestCase):
    start = date(2026, 11, 1)
    plan_day = date(2026, 11, 10)
    next_day = date(2026, 11, 11)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="impact-ops", name="任职联验部")
        cls.assignment = AssignmentDetails(cls.department.pk, "原岗位", "REGULAR")
        cls.job = hire_employee(full_name="联验主播", employee_no="IMPACT-001", hired_on=cls.start, assignment=cls.assignment)
        cls.other = hire_employee(full_name="联验场控", employee_no="IMPACT-002", hired_on=cls.start, assignment=cls.assignment)
        client = Client.objects.create(
            name="排班联验客户", client_code="C-IMPACT", code_month=cls.start, sequence_no=1,
            create_request_key="impact-client", create_request_fingerprint="a" * 64,
        )
        cls.rooms = []
        for number in (1, 2):
            project = Project.objects.create(
                client=client, project_code=f"P-IMPACT-{number}", code_month=cls.start, sequence_no=number,
                name=f"联验品牌 {number}", department=cls.department, starts_on=cls.start,
                create_request_key=f"impact-project-{number}", create_request_fingerprint="b" * 64,
            )
            room = LiveRoom.objects.create(room_code=str(number), name=f"联验房间 {number}")
            link = ProjectRoom.objects.create(project=project, room=room, valid_from=cls.start,
                                              status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
            record_project_member(project_id=project.pk, employee_id=cls.job.employee_id,
                                  role_code="HOST", project_room_id=link.pk, valid_from=cls.start)
            record_project_member(project_id=project.pk, employee_id=cls.other.employee_id,
                                  role_code="CONTROL", project_room_id=link.pk, valid_from=cls.start)
            cls.rooms.append(link)

    @staticmethod
    def at(day, hour):
        return datetime.combine(day, time(hour), tzinfo=timezone.get_default_timezone())

    def plan(self, key, day, start, end, *, room=0, end_day=None, primary=True, other=False):
        participants = []
        if primary:
            participants.append({"employee_id": self.job.employee_id, "role_code": "HOST"})
        if other:
            participants.append({"employee_id": self.other.employee_id, "role_code": "CONTROL"})
        return create_shift(
            project_room_id=self.rooms[room].pk, shift_key=key, shift_code="A", business_date=day,
            planned_start_at=self.at(day, start), planned_end_at=self.at(end_day or day, end), participants=participants,
        )

    def report(self, **overrides):
        args = {"employee_id": self.job.employee_id, "employment_id": self.job.pk,
                "date_from": self.plan_day, "date_to": self.next_day}
        with patch("apps.hr.services.schedule_impact.timezone.now", return_value=self.at(self.plan_day, 12)):
            return list_employee_schedule_impact(**(args | overrides))

    def test_current_plan_cross_brand_and_cross_day_uses_exact_pm_evidence(self):
        self.plan("already-started", self.plan_day, 9, 11)
        self.plan("other-person", self.plan_day, 14, 17, room=1, primary=False, other=True)
        first = self.plan("impact-cross-day", self.plan_day, 22, 2, end_day=self.next_day, other=True)
        release = release_schedule(
            project_id=self.rooms[0].project_id, release_code="impact-release", date_from=self.plan_day,
            date_to=self.next_day, shift_revisions={first.pk: 1}, base_revision_no=0,
        )
        frozen = release.items.get().published_snapshot
        second = self.plan("impact-other-brand", self.next_day, 9, 12, room=1)
        cancelled = self.plan("impact-cancelled", self.next_day, 14, 17)
        Shift.objects.filter(pk=cancelled.pk).update(status_code=Shift.Status.CANCELLED, cancel_reason="测试已取消")
        original = self.job.assignments.get()
        changed = transfer_assignment(
            employment_id=self.job.pk, effective_on=self.next_day,
            assignment=AssignmentDetails(self.department.pk, "新岗位", "REGULAR"),
        )
        self.assertNotIn("baseline_participants", get_shift_staffing_reviews([first])[first.pk])
        report = self.report()
        self.assertEqual((report["total"], [row["id"] for row in report["items"]]), (2, [first.pk, second.pk]))
        row = report["items"][0]
        self.assertEqual(row["status_code"], Shift.Status.PUBLISHED)
        self.assertEqual(row["person_status"], "REVIEW_REQUIRED")
        self.assertEqual(row["issues"], [{"code": "ASSIGNMENT_CHANGED", "role_code": "HOST", "effective_on": self.next_day.isoformat()}])
        self.assertEqual([source["role_code"] for source in row["baseline"]], ["HOST"])
        self.assertEqual([value["id"] for value in row["baseline"][0]["assignments"]], [original.pk])
        self.assertEqual([value["id"] for value in row["current"][0]["assignments"]], [original.pk, changed.pk])
        self.assertTrue(row["selected_employment_is_current"])
        self.assertEqual(report["items"][1]["project_id"], self.rooms[1].project_id)
        self.assertEqual(release.items.get().published_snapshot, frozen)

    def test_departure_and_rehire_keep_prior_and_other_appointment_distinct(self):
        affected = self.plan("impact-rehire", self.next_day, 9, 12)
        leave_employment(employment_id=self.job.pk, left_on=self.plan_day)
        row, = self.report()["items"]
        self.assertEqual((row["id"], row["person_status"], row["current"]), (affected.pk, "BLOCKED", []))
        self.assertTrue(row["selected_employment_in_baseline"])
        replacement = rehire_employee(employee_id=self.job.employee_id, hired_on=self.next_day, assignment=self.assignment,
                                      employee_no="IMPACT-003")
        row, = self.report()["items"]
        self.assertFalse(row["selected_employment_is_current"])
        self.assertEqual(row["current"][0]["employment_id"], replacement.pk)
        self.assertEqual(row["issues"][0]["code"], "EMPLOYMENT_CHANGED")
        self.assertTrue(self.report(employment_id=replacement.pk)["items"][0]["selected_employment_is_current"])
        self.assertIsNone(self.report(employment_id=self.other.pk))
        self.assertEqual(ShiftChange.objects.filter(shift=affected).count(), 1)

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_pages_and_returns_only_the_requested_employee_read_only(self):
        self.plan("impact-http-1", self.next_day, 9, 12, other=True)
        last = self.plan("impact-http-2", self.next_day, 14, 17)
        endpoint = f"/api/preview/employee-profiles/{self.job.employee_id}/schedule-impact/"
        args = {"employment_id": self.job.pk, "date_from": self.plan_day.isoformat(), "date_to": self.next_day.isoformat(), "page": 2}
        configured = settings.DATABASES["default"]["NAME"]
        with (
            patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))),
            patch("apps.hr.services.schedule_impact.timezone.now", return_value=self.at(self.plan_day, 12)),
            patch("apps.hr.services.schedule_impact.PAGE_SIZE", 1),
        ):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(endpoint, args)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertEqual((response.json()["page"], response.json()["items"][0]["id"]), (2, last.pk))
            self.assertNotIn(self.other.employee_no, response.content.decode())
            self.assertEqual(self.client.get(endpoint, args | {"date_to": "2026-12-11"}).status_code, 400)
            self.assertEqual(self.client.get(endpoint, args | {"employment_id": self.other.pk}).status_code, 404)
            self.assertEqual(self.client.get(endpoint, args, REMOTE_ADDR="192.0.2.12").status_code, 404)
