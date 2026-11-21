"""验证花名册按在职日组合筛选、历史归属和预览接口。"""

import re
from datetime import date
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.models import Assignment, Position, RecordStatus
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.hr.services.roster_search import list_roster_filter_options, search_roster
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectMember, ProjectRoom
from apps.pm.services.operations import record_project_member


class RosterSearchTests(TestCase):
    start = date(2026, 11, 1)
    old_day = date(2026, 11, 10)
    transfer_day = date(2026, 11, 11)

    @classmethod
    def setUpTestData(cls):
        cls.old_department = Department.objects.create(code="roster-old", name="历史运营部")
        cls.new_department = Department.objects.create(code="roster-new", name="现任管理部")
        cls.old_position = Position.objects.create(department=cls.old_department, code="specialist", name="内容专员")
        cls.new_position = Position.objects.create(department=cls.new_department, code="lead", name="管理主管")
        cls.primary = hire_employee(full_name="联验同名", hired_on=cls.start, assignment=cls.details(cls.old_position, 0))
        cls.other = hire_employee(full_name="联验同名", hired_on=cls.start, assignment=cls.details(cls.old_position, 0))
        client = Client.objects.create(
            name="花名册联验客户", client_code="C-ROSTER-26", code_month=cls.start, sequence_no=10,
            create_request_key="roster-search-client", create_request_fingerprint="b" * 64,
        )
        cls.project = Project.objects.create(
            client=client, project_code="ROSTER-26", code_month=cls.start, sequence_no=10,
            create_request_key="roster-search-fixture", create_request_fingerprint="c" * 64,
            name="花名册联验品牌", department=cls.new_department, starts_on=cls.start,
        )
        room = LiveRoom.objects.create(room_code="1", name="花名册联验直播间")
        cls.link = ProjectRoom.objects.create(
            project=cls.project, room=room, valid_from=cls.start, status_code=ConfirmationStatus.CONFIRMED,
            confirmed_at=timezone.now(),
        )

    @staticmethod
    def details(position, grade):
        return AssignmentDetails(
            department_id=position.department_id, position_id=position.pk,
            position_grade_level=grade, employment_type_code=Assignment.EmploymentType.REGULAR,
        )

    def member(self, job, role="HOST", **dates):
        return record_project_member(
            project_id=self.project.pk, employee_id=job.employee_id, role_code=role,
            project_room_id=None if role == "MANAGER" else self.link.pk,
            valid_from=self.start, **dates,
        )

    def ids(self, **filters):
        date_filter = {"as_of": self.old_day} | filters
        return [job.pk for job in search_roster(**date_filter)["records"]]

    def test_combines_all_conditions_and_uses_historical_assignment_not_project_role(self):
        self.member(self.primary, "HOST")
        self.member(self.primary, "MANAGER")
        transfer_assignment(
            employment_id=self.primary.pk, effective_on=self.transfer_day, assignment=self.details(self.new_position, 3),
        )
        self.old_position.is_active = False
        self.old_position.save(update_fields=["is_active"])
        self.old_department.is_active = False
        self.old_department.save(update_fields=["is_active"])
        filters = {
            "search": "联验", "project_id": self.project.pk, "department_id": self.old_department.pk,
            "position_id": self.old_position.pk, "grade_min": 0, "grade_max": 0,
            "hired_from": self.start, "hired_to": self.start,
        }
        self.assertEqual(self.ids(**filters), [self.primary.pk])
        self.assertEqual(self.ids(**(filters | {"search": self.primary.employee_no})), [self.primary.pk])
        self.assertEqual(self.ids(**(filters | {"search": self.other.employee_no})), [])
        self.assertEqual(self.ids(**(filters | {"as_of": self.transfer_day})), [])
        self.assertEqual(self.ids(**(filters | {
            "as_of": self.transfer_day, "department_id": self.new_department.pk,
            "position_id": self.new_position.pk, "grade_min": 3, "grade_max": 3,
        })), [self.primary.pk])
        self.assertEqual(self.ids(**(filters | {"hired_from": self.old_day, "hired_to": self.transfer_day})), [])
        self.assertEqual(list_roster_filter_options(kind="department", query="历史")["items"][0]["id"], self.old_department.pk)
        self.assertEqual(list_roster_filter_options(kind="position", query="specialist")["items"][0]["id"], self.old_position.pk)

    def test_project_day_and_membership_boundaries_distinguish_room_and_project_roles(self):
        self.member(self.primary)
        self.member(self.other, "MANAGER", valid_to=self.transfer_day)
        future = hire_employee(full_name="后来者", hired_on=self.start, assignment=self.details(self.old_position, 1))
        ProjectMember.objects.create(
            project=self.project, employee_id=future.employee_id, role_code="MANAGER", role_name_snapshot="部门经理",
            valid_from=self.start, status_code=ConfirmationStatus.DRAFT,
        )
        self.link.valid_to = self.transfer_day
        self.link.save(update_fields=["valid_to"])
        self.project.ends_on = self.old_day
        self.project.status_code = Project.Status.ENDED
        self.project.save(update_fields=["ends_on", "status_code"])
        self.assertCountEqual(self.ids(project_id=self.project.pk), [self.primary.pk, self.other.pk])
        self.assertEqual(self.ids(as_of=self.transfer_day, project_id=self.project.pk), [])
        # 项目仍存续也不会把过期的房间关系当作品牌关联。
        self.project.ends_on = None
        self.project.status_code = Project.Status.ONGOING
        self.project.save(update_fields=["ends_on", "status_code"])
        self.assertEqual(self.ids(as_of=self.transfer_day, project_id=self.project.pk), [])

    def test_active_appointment_date_and_hired_range_follow_rehire_episode(self):
        leave_employment(employment_id=self.primary.pk, left_on=self.old_day)
        rehired = rehire_employee(
            employee_id=self.primary.employee_id, hired_on=self.transfer_day, assignment=self.details(self.new_position, 1),
        )
        self.assertEqual(self.ids(search=self.primary.employee_no, hired_to=self.start), [self.primary.pk])
        self.assertEqual(self.ids(as_of=self.transfer_day, search=self.primary.employee_no), [])
        self.assertEqual(self.ids(as_of=self.transfer_day, search=rehired.employee_no, hired_from=self.transfer_day), [rehired.pk])
        self.assertEqual(self.ids(as_of=self.transfer_day, search=rehired.employee_no, hired_to=self.old_day), [])

    def test_left_roster_keeps_each_confirmed_episode_and_last_day(self):
        leave_employment(employment_id=self.primary.pk, left_on=self.old_day)
        self.assertEqual(self.ids(employment_state="LEFT"), [])
        self.assertIn(self.primary.pk, self.ids())
        next_job = rehire_employee(
            employee_id=self.primary.employee_id, hired_on=self.transfer_day, assignment=self.details(self.new_position, 3),
        )
        self.assertEqual(self.ids(as_of=self.transfer_day, employment_state="LEFT"), [self.primary.pk])
        self.assertIn(next_job.pk, self.ids(as_of=self.transfer_day))
        second_last_day = date(2026, 11, 15)
        leave_employment(employment_id=next_job.pk, left_on=second_last_day)
        self.assertEqual(self.ids(as_of=second_last_day, employment_state="LEFT"), [self.primary.pk])
        self.assertEqual(self.ids(as_of=date(2026, 11, 16), employment_state="LEFT"), [self.primary.pk, next_job.pk])
        self.assertEqual(self.ids(as_of=date(2026, 11, 16), employment_state="LEFT", hired_from=self.transfer_day), [next_job.pk])

    def test_left_filters_match_last_day_assignment_and_brand(self):
        self.member(self.primary, valid_to=self.transfer_day)
        self.member(self.other, "MANAGER", valid_to=self.old_day)
        transfer_assignment(
            employment_id=self.primary.pk, effective_on=self.old_day, assignment=self.details(self.new_position, 3),
        )
        leave_employment(employment_id=self.primary.pk, left_on=self.old_day)
        leave_employment(employment_id=self.other.pk, left_on=self.old_day)
        selected = {
            "as_of": self.transfer_day, "employment_state": "LEFT", "project_id": self.project.pk,
            "department_id": self.new_department.pk, "position_id": self.new_position.pk, "grade_min": 3, "grade_max": 3,
        }
        window = search_roster(**selected)["records"]
        self.assertEqual([job.pk for job in window], [self.primary.pk])
        self.assertEqual(window[0].effective_assignments[0].position_id, self.new_position.pk)
        self.assertEqual(self.ids(as_of=self.transfer_day, employment_state="LEFT", project_id=self.project.pk), [self.primary.pk])
        self.assertEqual(self.ids(**(selected | {"position_id": self.old_position.pk})), [])

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_left_preview_supports_exact_profile_and_original_number_lookup(self):
        leave_employment(employment_id=self.primary.pk, left_on=self.old_day)
        path = "/api/preview/roster/"
        args = {"as_of": self.transfer_day.isoformat(), "employment_state": "LEFT", "q": self.primary.employee_no}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(path, args)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertEqual(response.json()["employment_state"], "LEFT")
            item, = response.json()["items"]
            self.assertEqual((item["id"], item["left_on"], item["position_grade_level"]), (self.primary.pk, self.old_day.isoformat(), 0))
            profile = self.client.get(
                f"/api/preview/employee-profiles/{item['employee_id']}/", {"employment_id": item["id"]},
            )
            self.assertEqual(profile.status_code, 200)
            self.assertEqual(profile.json()["employment"]["employee_no"], self.primary.employee_no)
            former = self.client.get("/api/preview/former-employments/", {"employee_no": item["employee_no"]})
            self.assertEqual(former.status_code, 200)
            self.assertEqual(former.json()["employee_id"], self.primary.employee_id)
            self.assertEqual(self.client.get(path, args | {"as_of": self.old_day.isoformat()}).json()["items"], [])
            self.assertEqual(self.client.get(path, args | {"employment_state": "ARCHIVED"}).status_code, 400)

    def test_missing_or_overlapping_assignment_is_not_given_a_filtered_grade(self):
        self.other.assignments.update(position_grade_level=None)
        self.assertEqual(self.ids(grade_min=0), [self.primary.pk])
        Assignment.objects.create(
            employment=self.primary, valid_from=self.old_day, department=self.new_department, position=self.new_position,
            position_name=self.new_position.name, department_name_snapshot=self.new_department.name, position_grade_level=3,
            employment_type_code=Assignment.EmploymentType.REGULAR, change_type_code=Assignment.ChangeType.TRANSFER,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        self.assertEqual(self.ids(grade_min=0), [])
        self.assertCountEqual(self.ids(), [self.primary.pk, self.other.pk])
        with self.assertRaises(ValidationError):
            self.ids(grade_min=2, grade_max=1)

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_http_pagination_validation_and_private_preview(self):
        endpoint = "/api/preview/roster/"
        params = {"as_of": self.old_day.isoformat(), "q": "联验", "grade_min": "0"}
        configured = settings.DATABASES["default"]["NAME"]
        with (
            patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))),
            patch("apps.hr.services.roster_search.PAGE_SIZE", 1),
        ):
            with CaptureQueriesContext(connection) as queries:
                first = self.client.get(endpoint, params)
            self.assertEqual(first.status_code, 200)
            self.assertIn("no-store", first["Cache-Control"])
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertEqual((first.json()["total"], first.json()["page_size"], first.json()["items"][0]["id"]), (2, 1, self.primary.pk))
            self.assertEqual(first.json()["items"][0]["position_grade_level"], 0)
            second = self.client.get(endpoint, params | {"page": "2"}).json()
            self.assertEqual((second["page"], second["items"][0]["id"]), (2, self.other.pk))
            option = self.client.get(f"{endpoint}filter-options/", {"kind": "project", "q": "ROSTER-26"})
            self.assertEqual((option.status_code, option.json()["items"][0]["id"]), (200, self.project.pk))
            for invalid in (
                {"grade_min": "0.1"}, {"grade_min": "2", "grade_max": "1"}, {"page": "0"},
                {"hired_from": "2026-11-11", "hired_to": "2026-11-10"}, {"project_id": "0"},
                {"department_id": ["1", "2"]}, {"age": "20"},
            ):
                with self.subTest(invalid=invalid):
                    self.assertEqual(self.client.get(endpoint, params | invalid).status_code, 400)
            self.assertEqual(self.client.get(endpoint, params, REMOTE_ADDR="192.0.2.12").status_code, 404)
        with override_settings(ROOT_URLCONF="config.urls"):
            self.assertEqual(self.client.get(endpoint, params).status_code, 404)
