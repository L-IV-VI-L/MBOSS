"""核对实播归因查询的历史任用和个人 GSV 边界。"""

import re
from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.models import Assignment, Employment, Position, RecordStatus
from apps.hr.services.achievement_sources import get_achievement_source_detail, list_achievement_options, list_achievement_sources
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.org.models import Department
from apps.pm.metrics_models import MetricCapture, PerformanceAttribution, SessionMetric
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion


class AchievementSourcesTests(TestCase):
    month = date(2026, 11, 1)
    old_day = date(2026, 11, 3)
    new_day = date(2026, 11, 4)

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="ach", name="业绩来源部")
        cls.old_position = Position.objects.create(department=cls.department, code="old", name="原运营岗位")
        cls.new_position = Position.objects.create(department=cls.department, code="new", name="新运营岗位")
        cls.job = hire_employee(full_name="业绩来源样例", hired_on=cls.month, assignment=cls.assignment(cls.old_position))
        cls.room = LiveRoom.objects.create(room_code="1", name="测试直播间")
        client = Client.objects.create(client_code="C202611001", code_month=cls.month, sequence_no=1, name="测试客户",
                                       create_request_key="ach-client", create_request_fingerprint="a" * 64)
        cls.project = cls.brand(client, 1)
        cls.other_project = cls.brand(client, 2)

    @staticmethod
    def assignment(position, kind=Assignment.EmploymentType.REGULAR):
        return AssignmentDetails(position.department_id, employment_type_code=kind, position_id=position.pk)

    @classmethod
    def brand(cls, client, index):
        project = Project.objects.create(
            client=client, project_code=f"P20261100{index}", code_month=cls.month, sequence_no=index,
            name=f"测试品牌 {index}", department=cls.department, starts_on=cls.month,
            create_request_key=f"ach-project-{index}", create_request_fingerprint="b" * 64,
        )
        ProjectVersion.objects.create(
            project=project, revision_no=1, effective_from_at=timezone.now(), recorded_at=timezone.now(),
            department=cls.department, department_name_snapshot=cls.department.name,
            project_name_snapshot=project.name, project_status_code=Project.Status.ONGOING,
        )
        ProjectRoom.objects.create(project=project, room=cls.room, valid_from=cls.month, status_code=ConfirmationStatus.CONFIRMED,
                                   confirmed_at=timezone.now())
        return project

    def _participant(self, day, project=None, *, prior=None, confirmed=True, room=None, session=None, employee_id=None, role="HOST"):
        if prior is not None:
            session = prior.session
            begin, end = prior.joined_at, prior.left_at
        elif session is not None:
            begin, end = session.actual_start_at, session.actual_end_at
        else:
            project = project or self.project
            begin = datetime.combine(day, datetime.min.time(), timezone.get_default_timezone()) + timedelta(hours=22)
            end = begin + timedelta(hours=3)
            room = room or project.room_links.get()
            session = LiveSession.objects.create(
                project_room=room, project_version=project.versions.get(),
                session_key=f"ACH-{project.pk}-{room.pk}-{day}", business_date=day, actual_start_at=begin, actual_end_at=end,
                duration_seconds=10800, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
            )
        return LiveParticipant.objects.create(
            session=session, employee_id=employee_id or self.job.employee_id, role_code=role, joined_at=begin, left_at=end, duration_seconds=10800,
            status_code=ConfirmationStatus.CONFIRMED if confirmed else ConfirmationStatus.DRAFT,
            confirmed_at=timezone.now() if confirmed else None,
            **({"supersedes": prior, "participant_key": prior.participant_key, "revision_no": prior.revision_no + 1,
                "correction_reason": "参与依据核对"} if prior else {}),
        )

    def _capture(self, participant, key, *, amount=None, prior=None, confirmed=True):
        session = participant.session
        return MetricCapture.objects.create(
            project=session.project_room.project, project_room=session.project_room, session=session,
            live_participant=participant if amount is not None else None, capture_key=key, source_system_code="IMPORT",
            source_record_key=key, source_version_key="2" if prior else "1", source_fingerprint="c" * 64,
            scope_code=MetricCapture.Scope.PARTICIPANT if amount is not None else MetricCapture.Scope.SESSION,
            captured_at=participant.left_at, reading_kind_code=MetricCapture.ReadingKind.INTERVAL,
            gsv=amount, status_code=ConfirmationStatus.CONFIRMED if confirmed else ConfirmationStatus.DRAFT,
            confirmed_at=timezone.now() if confirmed else None,
            **({"supersedes": prior, "revision_no": 2} if prior else {}),
        )

    def _attribute(self, participant, key, *, amount=None):
        capture = self._capture(participant, f"{key}-room")
        source = self._capture(participant, f"{key}-personal", amount=amount) if amount is not None else None
        interval = SessionMetric.objects.create(
            session=participant.session, metric_key=key, end_capture=capture, interval_start_at=participant.joined_at,
            interval_end_at=participant.left_at, duration_seconds=10800, calculation_version="test", calculation_snapshot={},
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        return PerformanceAttribution.objects.create(
            live_participant=participant, session_metric=interval, metric_key=key, attributed_gsv=amount,
            gsv_source_capture=source, attributed_duration_seconds=10800, attribution_method_code=PerformanceAttribution.Method.MANUAL,
            calculation_version="test", calculation_snapshot={}, status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    def _list(self, **kwargs):
        return list_achievement_sources(start_on=self.old_day, end_on=self.new_day, **kwargs)["items"]

    def test_combined_filter_uses_business_day_historical_position_and_rehire_number(self):
        old = self._participant(self.old_day)
        self._participant(self.old_day, self.other_project)
        leave_employment(employment_id=self.job.pk, left_on=self.old_day)
        current = rehire_employee(employee_id=self.job.employee_id, hired_on=self.new_day, assignment=self.assignment(self.new_position))
        later = self._participant(self.new_day)
        Position.objects.filter(pk=self.old_position.pk).update(name="已重命名岗位", is_active=False)
        choices = list_achievement_options(kind="position", query="已重命名岗位")
        self.assertEqual(choices["items"][0]["id"], self.old_position.pk)
        self.assertEqual([row["participant_id"] for row in self._list(position_id=self.old_position.pk)],
                         [old.pk, self.other_project.room_links.get().live_sessions.get().participants.get().pk])
        self.assertEqual([row["participant_id"] for row in self._list(project_id=self.project.pk)], [later.pk, old.pk])
        old_row, = self._list(project_id=self.project.pk, position_id=self.old_position.pk)
        self.assertEqual((old_row["employee_no"], old_row["position_name"], old_row["role_code"]),
                         (self.job.employee_no, "原运营岗位", "HOST"))
        self.assertEqual(old_row["business_date"], self.old_day)
        self.assertTrue(old_row["left_at"].startswith(self.new_day.isoformat()))
        latest, = self._list(project_id=self.project.pk, position_id=self.new_position.pk)
        self.assertEqual((latest["participant_id"], latest["employment_id"]), (later.pk, current.pk))

    def test_ambiguous_employment_and_legacy_position_are_never_guessed(self):
        participant = self._participant(self.old_day)
        job = Employment.objects.create(employee_id=self.job.employee_id, employee_no="OVERLAP", episode_no=2,
                                        hired_on=self.old_day, status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now())
        item, = self._list(project_id=self.project.pk)
        self.assertEqual((item["history_status"], item["employee_no"]), ("EMPLOYMENT_AMBIGUOUS", None))
        self.assertFalse(self._list(position_id=self.old_position.pk))
        self.assertFalse(self._list(department_id=self.department.pk, employment_type_code="REGULAR"))
        job.delete()
        Assignment.objects.filter(employment=self.job).update(position=None)
        item, = self._list()
        self.assertEqual((item["history_status"], item["position_name"]), ("POSITION_UNLINKED", "原运营岗位"))
        self.assertEqual(get_achievement_source_detail(participant_id=participant.pk)["participant"]["history_status"], "POSITION_UNLINKED")

    def test_composed_dimensions_keep_historical_snapshots_and_distinct_room_role_sources(self):
        another_department = Department.objects.create(code="ach-alt", name="后续人事部门")
        position = Position.objects.create(department=another_department, code="part", name="兼职运营")
        colleague = hire_employee(full_name="同名业绩来源样例", hired_on=self.month, assignment=self.assignment(self.old_position))
        another_room = LiveRoom.objects.create(room_code="2", name="同品牌另一直播间")
        second_room = ProjectRoom.objects.create(project=self.project, room=another_room, valid_from=self.month,
                                                 status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        first = self._participant(self.old_day, room=self.project.room_links.get(room=self.room))
        second = self._participant(self.old_day, room=second_room)
        control = self._participant(self.old_day, session=first.session, role="CONTROL")
        self._participant(self.old_day, self.other_project)
        self._participant(self.old_day, session=first.session, employee_id=colleague.employee_id)
        self._attribute(first, "filter-first", amount="9.25")
        self._attribute(second, "filter-second", amount="18")
        self._attribute(control, "filter-control", amount="4")
        leave_employment(employment_id=self.job.pk, left_on=self.old_day)
        next_job = rehire_employee(employee_id=self.job.employee_id, hired_on=self.new_day,
                                  assignment=self.assignment(position, Assignment.EmploymentType.PART_TIME))
        latest = self._participant(self.new_day, room=second_room)
        Department.objects.filter(pk=self.department.pk).update(name="已改名并停用部门", is_active=False)

        scope = {"employee_id": self.job.employee_id, "project_id": self.project.pk}
        hosts = self._list(**scope, department_id=self.department.pk, employment_type_code="REGULAR",
                           position_id=self.old_position.pk, role_code="HOST")
        self.assertEqual([(row["participant_id"], row["personal_gsv"]) for row in hosts],
                         [(first.pk, "9.250000"), (second.pk, "18.000000")])
        self.assertEqual({row["department_name"] for row in hosts}, {"业绩来源部"})
        self.assertEqual({row["employment_type_code"] for row in hosts}, {"REGULAR"})
        self.assertEqual([row["participant_id"] for row in self._list(**scope, role_code="CONTROL")], [control.pk])
        self.assertEqual(len(self._list(**scope)), 4)
        self.assertFalse(self._list(**scope, department_id=self.department.pk, employment_type_code="PART_TIME"))
        part_time, = self._list(**scope, employment_type_code="PART_TIME")
        self.assertEqual((part_time["participant_id"], part_time["department_id"], part_time["employee_no"]),
                         (latest.pk, another_department.pk, next_job.employee_no))
        self.assertEqual(list_achievement_options(kind="department", query="已改名并停用")["items"],
                         [{"id": self.department.pk, "label": "已改名并停用部门 · ach"}])
        self.assertEqual(list_achievement_options(kind="employee", query=self.job.employee_no)["items"],
                         [{"id": self.job.employee_id, "label": f"业绩来源样例 · {self.job.employee_no}"}])
        self.assertEqual(len(list_achievement_options(kind="employee", query="业绩来源样例")["items"]), 2)
        history = get_achievement_source_detail(participant_id=second.pk)["participant"]
        self.assertEqual((history["department_name"], history["employment_type_code"], history["employee_no"]),
                         ("业绩来源部", "REGULAR", self.job.employee_no))

    def test_history_filters_cannot_select_one_of_two_confirmed_assignments(self):
        self._participant(self.new_day)
        pending = Assignment.objects.create(
            employment=self.job, valid_from=self.new_day, department=self.department, position=self.new_position,
            employment_type_code="PART_TIME", change_type_code="CORRECTION", status_code=RecordStatus.DRAFT,
        )
        self.assertEqual(len(self._list(department_id=self.department.pk, employment_type_code="REGULAR")), 1)
        self.assertFalse(self._list(employment_type_code="PART_TIME"))
        Assignment.objects.filter(pk=pending.pk).update(status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now())
        row, = self._list(employee_id=self.job.employee_id)
        self.assertEqual(row["history_status"], "ASSIGNMENT_AMBIGUOUS")
        self.assertIsNone(row["employment_type_code"])
        self.assertFalse(self._list(department_id=self.department.pk))
        self.assertFalse(self._list(employment_type_code="PART_TIME"))

    def test_missing_explicit_zero_and_stale_personal_source_remain_distinct(self):
        participant = self._participant(self.old_day)
        self.assertEqual(self._list()[0]["gsv_status"], "MISSING")
        self._attribute(participant, "known-zero", amount="0")
        row, = self._list()
        self.assertEqual((row["gsv_status"], row["personal_gsv"]), ("CONFIRMED", "0.000000"))
        zero = participant.attributions.get()
        missing = self._attribute(participant, "missing")
        self.assertEqual(self._list()[0]["gsv_status"], "INCOMPLETE")
        detail = get_achievement_source_detail(participant_id=participant.pk)
        self.assertEqual({item["attribution_id"]: item["personal_gsv"] for item in detail["items"]}, {zero.pk: "0.000000", missing.pk: None})
        source = zero.gsv_source_capture
        updated = self._capture(participant, source.capture_key, amount="60", prior=source, confirmed=False)
        self.assertEqual(self._list()[0]["gsv_status"], "INCOMPLETE")
        MetricCapture.objects.filter(pk=updated.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        self.assertEqual(self._list()[0]["gsv_status"], "NEEDS_REVIEW")
        detail = get_achievement_source_detail(participant_id=participant.pk)
        frozen = next(item for item in detail["items"] if item["attribution_id"] == zero.pk)
        self.assertEqual((frozen["status_code"], frozen["personal_gsv"], frozen["capture_id"]), ("NEEDS_REVIEW", "0.000000", source.pk))

    def test_physical_history_keeps_prior_source_and_new_participation_does_not_copy_gsv(self):
        old = self._participant(self.old_day)
        self._attribute(old, "history", amount="31.253")
        self._attribute(old, "other-interval", amount="2")
        self.assertEqual(self._list()[0]["gsv_status"], "MULTIPLE")
        newer = self._participant(self.old_day, prior=old, confirmed=False)
        self.assertEqual(self._list()[0]["participant_id"], old.pk)
        LiveParticipant.objects.filter(pk=newer.pk).update(status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        row, = self._list()
        self.assertEqual((row["participant_id"], row["gsv_status"], row["personal_gsv"]), (newer.pk, "MISSING", None))
        historical = get_achievement_source_detail(participant_id=old.pk)
        self.assertFalse(historical["current"])
        self.assertEqual({source["personal_gsv"] for source in historical["items"]}, {"31.253000", "2.000000"})
        self.assertEqual({source["status_code"] for source in historical["items"]}, {"HISTORICAL"})

    @override_settings(ROOT_URLCONF="apps.pm.tests.hr_achievement_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_http_pages_and_protects_read_only_personal_sources(self):
        first = self._participant(self.old_day)
        transfer_assignment(employment_id=self.job.pk, effective_on=self.new_day, assignment=self.assignment(self.new_position))
        last = self._participant(self.new_day)
        root = "/api/preview/hr-achievement/"
        args = {"start_on": self.old_day.isoformat(), "end_on": self.new_day.isoformat()}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))), patch(
            "apps.hr.services.achievement_sources.PAGE_SIZE", 1,
        ):
            with CaptureQueriesContext(connection) as queries:
                page = self.client.get(root, args)
            self.assertEqual((page.status_code, page["Cache-Control"], page.json()["total"]), (200, "no-store", 2))
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertEqual(page.json()["items"][0]["participant_id"], last.pk)
            self.assertEqual(self.client.get(root, args | {"page": "2"}).json()["items"][0]["participant_id"], first.pk)
            filtered = self.client.get(root, args | {
                "department_id": str(self.department.pk), "employee_id": str(self.job.employee_id),
                "employment_type_code": "REGULAR", "role_code": "HOST", "position_id": str(self.old_position.pk),
            })
            self.assertEqual((filtered.status_code, filtered.json()["items"][0]["participant_id"]), (200, first.pk))
            self.assertEqual(self.client.get(root, args | {"employment_type_code": "UNKNOWN"}).status_code, 400)
            self.assertEqual(self.client.get(root, args | {"role_code": "MANAGER"}).status_code, 400)
            self.assertEqual(self.client.get(f"{root}{first.pk}/").status_code, 200)
            self.assertNotIn("salary", page.content.decode())
            self.assertEqual(self.client.get(root, args | {"end_on": "2027-12-01"}).status_code, 400)
            self.assertEqual(self.client.get(root, args, REMOTE_ADDR="192.0.2.12").status_code, 404)
