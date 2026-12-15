"""验证跨日计划、人员归属、历史改班和发布通知证据。"""

from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, Employee, RecordStatus
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom
from apps.pm.schedule_models import ScheduleNotification, Shift, ShiftChange
from apps.pm.services.operations import record_project_member
from apps.pm.services.schedule_staffing import StaffingReviewError
from apps.pm.services.scheduling import (
    create_shift,
    get_shift_staffing_reviews,
    record_notification_result,
    release_schedule,
    review_shift_change,
    review_shift_staffing,
    revise_shift,
    save_shift_template,
    schedule_notification,
)


class SchedulingTests(TestCase):
    """通过业务服务验证计划和发布写入边界。"""

    month = date(2026, 11, 1)
    today = date(2026, 11, 11)
    zone = ZoneInfo("Asia/Shanghai")

    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="schedule-operations", name="排班运营")
        cls.client_record = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="排班客户",
            create_request_key="fixture-client", create_request_fingerprint="a" * 64,
        )
        cls.project = cls._project(1)
        cls.other_project = cls._project(2)
        first_room = LiveRoom.objects.create(room_code="1", name="一号直播间")
        cls.room = cls._room_link(cls.project, first_room)
        cls.shared_room = cls._room_link(cls.other_project, first_room)
        cls.other_room = cls._room_link(cls.other_project, LiveRoom.objects.create(room_code="2", name="二号直播间"))
        cls.host = cls._hire("测试主播", "SCHEDULE.HOST.0001")
        cls.second_host = cls._hire("第二主播", "SCHEDULE.HOST.0002")
        cls.control = cls._hire("测试场控", "SCHEDULE.CONTROL.0001")
        cls._member(cls.room, cls.host)
        cls._member(cls.room, cls.second_host, valid_to=cls.today + timedelta(days=1))
        cls._member(cls.room, cls.control, "CONTROL")
        cls._member(cls.shared_room, cls.control, "CONTROL")
        cls._member(cls.other_room, cls.host)

    @classmethod
    def _hire(cls, name, number):
        return hire_employee(
            full_name=name, employee_no=number, hired_on=cls.month,
            assignment=AssignmentDetails(department_id=cls.department.pk, position_name="运营岗位", employment_type_code="REGULAR"),
        ).employee

    @classmethod
    def _project(cls, number):
        return Project.objects.create(
            client=cls.client_record, project_code=f"P202611{number:04d}", code_month=cls.month, sequence_no=number,
            create_request_key=f"fixture-project-{number}", create_request_fingerprint="b" * 64,
            name=f"品牌项目 {number}", department=cls.department, starts_on=cls.month,
        )

    @classmethod
    def _room_link(cls, project, room):
        return ProjectRoom.objects.create(
            project=project, room=room, valid_from=cls.month,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )

    @classmethod
    def _member(cls, room, employee, role_code="HOST", *, valid_to=None):
        return record_project_member(
            project_id=room.project_id, employee_id=employee.id, role_code=role_code,
            project_room_id=room.id, valid_from=cls.month, valid_to=valid_to,
        )

    def _at(self, day, hour):
        return datetime.combine(day, time(hour), tzinfo=self.zone)

    def _plan(self, *, key="shift-1", day=None, room=None, start_hour=9, end_hour=12, participants=None):
        day = day or self.today
        return create_shift(
            project_room_id=(room or self.room).id, shift_key=key, shift_code="A", business_date=day,
            planned_start_at=self._at(day, start_hour), planned_end_at=self._at(day, end_hour),
            participants=participants or [{"employee_id": self.host.id, "role_code": "HOST"}],
        )

    def _publish(self, shift, *, base=0, revision=None, date_to=None, release_code="release-1"):
        return release_schedule(
            project_id=shift.project_room.project_id, release_code=release_code, date_from=shift.business_date,
            date_to=date_to or shift.business_date, shift_revisions={shift.id: revision or shift.current_revision_no},
            base_revision_no=base,
        )

    def test_cross_day_template_versions_do_not_rewrite_existing_plans(self):
        args = {
            "project_room_id": self.room.id, "shift_code": "A",
            "start_time": time(22), "end_time": time(2), "valid_from": self.month,
            "valid_to": self.today + timedelta(days=7),
        }
        with self.assertRaises(ValidationError):
            save_shift_template(**args)
        template = save_shift_template(**args, end_day_offset=1)
        self.assertEqual(save_shift_template(**args, end_day_offset=1).id, template.id)
        opening = {
            "project_room_id": self.room.id, "shift_key": "night-shift", "business_date": self.today,
            "template_id": template.id, "participants": [{"employee_id": self.host.id, "role_code": "HOST"}],
        }
        shift = create_shift(**opening)
        self.assertEqual(shift.planned_start_at, self._at(self.today, 22))
        self.assertEqual(shift.planned_end_at, self._at(self.today + timedelta(days=1), 2))
        new_template = save_shift_template(**{
            **args, "valid_from": self.today + timedelta(days=1), "start_time": time(21),
        }, end_day_offset=1)
        template.refresh_from_db()
        self.assertEqual(template.valid_to, new_template.valid_from)
        self.assertEqual(create_shift(**opening).id, shift.id)
        shift.refresh_from_db()
        self.assertEqual(shift.planned_start_at, self._at(self.today, 22))
        self.assertEqual(shift.changes.get().after_snapshot["revision_no"], 1)
        with self.assertRaises(ValidationError):
            create_shift(**{**opening, "shift_key": "wrong-template", "business_date": new_template.valid_from})

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_shift_end_must_be_recordable_on_business_day_or_next_day(self, _localdate):
        """下班时间按北京时间核验，次日深夜可排，跨第二个零点无法登记下班读数。"""
        with self.assertRaisesMessage(ValidationError, "当天或次日"):
            save_shift_template(
                project_room_id=self.room.pk, shift_code="A", valid_from=self.month,
                start_time=time(23), end_time=time(1), end_day_offset=2,
            )
        start = self._at(self.today, 23)
        second_midnight = self._at(self.today + timedelta(days=2), 0)
        plan = {
            "project_room_id": self.room.pk, "business_date": self.today, "shift_code": "A",
            "shift_key": "night-boundary", "planned_start_at": start,
            "participants": [{"employee_id": self.host.pk, "role_code": "HOST"}],
        }
        for invalid_end in (second_midnight.astimezone(ZoneInfo("UTC")), second_midnight + timedelta(hours=1)):
            with self.assertRaisesMessage(ValidationError, "跨两个午夜"):
                create_shift(**plan, planned_end_at=invalid_end)
        with self.assertRaisesMessage(ValidationError, "时段超出可用日期"):
            create_shift(**plan, planned_end_at=datetime.max.replace(tzinfo=ZoneInfo("UTC")))
        self.assertFalse(Shift.objects.exists())
        shift = create_shift(**plan, planned_end_at=second_midnight - timedelta(seconds=1))
        with self.assertRaisesMessage(ValidationError, "跨两个午夜"):
            revise_shift(shift_id=shift.pk, base_revision_no=1, planned_end_at=second_midnight)
        self.assertEqual(shift.changes.count(), 1)

    def test_rejects_wrong_room_role_and_invalid_or_expired_dual_host_shares(self):
        hosts = [
            {"employee_id": self.host.id, "role_code": "HOST", "performance_share": "0.6"},
            {"employee_id": self.second_host.id, "role_code": "HOST", "performance_share": "0.5"},
        ]
        with self.assertRaises(ValidationError):
            self._plan(participants=hosts)
        hosts[1]["performance_share"] = "0.3"
        other_member = ProjectRoom.objects.get(pk=self.other_room.id).members.get(employee=self.host)
        with self.assertRaises(ValidationError):
            self._plan(participants=[{**hosts[0], "member_id": other_member.id}])
        with self.assertRaises(ValidationError):
            self._plan(participants=[{"employee_id": self.host.id, "role_code": "CONTROL"}])

        create = {
            "project_room_id": self.room.id, "shift_key": "night", "shift_code": "B", "business_date": self.today,
            "planned_start_at": self._at(self.today, 22), "participants": hosts,
        }
        next_day = self.today + timedelta(days=1)
        with self.assertRaises(ValidationError):
            create_shift(**create, planned_end_at=self._at(next_day, 1))
        shift = create_shift(**create, planned_end_at=self._at(next_day, 0))
        self.assertEqual(str(shift.participants.get(employee=self.second_host).performance_share), "0.30000000")
        self.assertEqual(shift.participants.count(), 2)

    def test_conflicts_across_projects_for_physical_room_and_employee(self):
        first = self._plan()
        self.assertEqual(self._plan().pk, first.pk)
        with self.assertRaises(ValidationError):
            self._plan(key=first.shift_key, end_hour=13)
        with self.assertRaises(ValidationError):
            self._plan(
                key="same-physical-room", room=self.shared_room,
                participants=[{"employee_id": self.control.id, "role_code": "CONTROL"}],
            )
        with self.assertRaises(ValidationError):
            self._plan(key="same-employee", room=self.other_room)
        adjacent = self._plan(key="adjacent", room=self.other_room, start_hour=12, end_hour=13)
        self.assertEqual(adjacent.planned_start_at, first.planned_end_at)
        self.assertEqual(Shift.objects.count(), 2)
        self.assertEqual(ShiftChange.objects.count(), 2)

    def test_requires_confirmed_employment_and_rejects_overlapping_assignments(self):
        bare = Employee.objects.create(full_name="尚未办理入职")
        self._member(self.room, bare)
        with self.assertRaises(StaffingReviewError) as missing:
            self._plan(participants=[{"employee_id": bare.pk, "role_code": "HOST"}])
        self.assertEqual(missing.exception.staffing_review["issues"][0]["code"], "EMPLOYMENT_NOT_COVERED")

        job = self.host.latest_employment.assignments.get()
        job.status_code = RecordStatus.DRAFT
        job.save(update_fields=["status_code"])
        with self.assertRaises(StaffingReviewError) as no_assignment:
            self._plan()
        self.assertEqual(no_assignment.exception.staffing_review["issues"][0]["code"], "ASSIGNMENT_NOT_COVERED")
        job.status_code = RecordStatus.CONFIRMED
        job.save(update_fields=["status_code"])
        Assignment.objects.create(
            employment=job.employment, department=self.department, valid_from=self.today,
            employment_type_code=Assignment.EmploymentType.REGULAR, change_type_code=Assignment.ChangeType.CORRECTION,
            status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        with self.assertRaises(StaffingReviewError) as overlapping:
            self._plan()
        self.assertEqual(overlapping.exception.staffing_review["issues"][0]["code"], "ASSIGNMENT_MULTIPLE")
        self.assertFalse(Shift.objects.exists())

    def test_includes_final_workday_and_excludes_an_exact_midnight_end(self):
        leave_employment(employment_id=self.host.latest_employment_id, left_on=self.today)
        next_day = self.today + timedelta(days=1)
        opening = {
            "project_room_id": self.room.pk, "shift_code": "A", "business_date": self.today,
            "planned_start_at": self._at(self.today, 22), "participants": [{"employee_id": self.host.pk, "role_code": "HOST"}],
        }
        with self.assertRaises(StaffingReviewError) as extends:
            create_shift(**opening, shift_key="past-last-day", planned_end_at=self._at(next_day, 1))
        self.assertEqual(extends.exception.staffing_review["issues"][0]["code"], "EMPLOYMENT_NOT_COVERED")
        shift = create_shift(**opening, shift_key="last-midnight", planned_end_at=self._at(next_day, 0))
        source = shift.changes.get().after_snapshot["staffing_review"]["participants"][0]
        self.assertEqual(source["employment_left_on"], self.today.isoformat())
        self.assertEqual(source["assignment_valid_to"], next_day.isoformat())

    def test_contiguous_cross_midnight_assignments_keep_both_sources(self):
        next_day = self.today + timedelta(days=1)
        original_job = self.host.latest_employment.assignments.get()
        opening = {
            "project_room_id": self.room.pk, "shift_key": "cross-midnight", "shift_code": "A", "business_date": self.today,
            "planned_start_at": self._at(self.today, 22), "planned_end_at": self._at(next_day, 2),
            "participants": [{"employee_id": self.host.pk, "role_code": "HOST"}],
        }
        shift = create_shift(**opening)
        first = self._publish(shift)
        new_job = transfer_assignment(
            employment_id=self.host.latest_employment_id, effective_on=next_day,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="午夜起效的新岗位", employment_type_code="PART_TIME"),
        )
        state = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual((state["status_code"], state["issues"][0]["effective_on"]), ("REVIEW_REQUIRED", next_day.isoformat()))
        review_shift_staffing(shift_id=shift.pk, base_revision_no=1, fingerprint=state["fingerprint"], reason="核对跨日两段任职")
        shift.refresh_from_db()
        second = self._publish(shift, base=1)
        former = first.items.get().published_snapshot["staffing_review"]["participants"][0]
        frozen = second.items.get().published_snapshot["staffing_review"]["participants"][0]
        self.assertNotIn("assignments", former)
        self.assertEqual(frozen["assignment_id"], original_job.pk)
        self.assertEqual([row["assignment_id"] for row in frozen["assignments"]], [original_job.pk, new_job.pk])

        # 同样的连续覆盖也适用于初次创建，不要求先走复核。
        self._member(self.other_room, self.control, "CONTROL")
        transfer_assignment(
            employment_id=self.control.latest_employment_id, effective_on=next_day,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="新场控岗位", employment_type_code="REGULAR"),
        )
        fresh = create_shift(**(opening | {"project_room_id": self.other_room.pk, "shift_key": "new-cross-midnight",
                                          "participants": [{"employee_id": self.control.pk, "role_code": "CONTROL"}]}))
        self.assertEqual(len(fresh.changes.get().after_snapshot["staffing_review"]["participants"][0]["assignments"]), 2)

    def test_cross_midnight_assignment_gap_and_two_employments_remain_blocked(self):
        next_day = self.today + timedelta(days=1)
        original_job = self.host.latest_employment.assignments.get()
        transfer_assignment(
            employment_id=self.host.latest_employment_id, effective_on=next_day,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="下一段任职", employment_type_code="REGULAR"),
        )
        original_job.valid_to = self.today
        original_job.save(update_fields=["valid_to"])
        opening = {"project_room_id": self.room.pk, "shift_key": "cross-gap", "shift_code": "A", "business_date": self.today,
                   "planned_start_at": self._at(self.today, 22), "planned_end_at": self._at(next_day, 2)}
        with self.assertRaises(StaffingReviewError) as gap:
            create_shift(**opening, participants=[{"employee_id": self.host.pk, "role_code": "HOST"}])
        self.assertEqual(gap.exception.staffing_review["issues"][0]["code"], "ASSIGNMENT_NOT_COVERED")

        leave_employment(employment_id=self.control.latest_employment_id, left_on=self.today)
        rehire_employee(
            employee_id=self.control.pk, hired_on=next_day, employee_no="SCHEDULE.CONTROL.0002",
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="再入职岗位", employment_type_code="REGULAR"),
        )
        with self.assertRaises(StaffingReviewError) as two_employments:
            create_shift(**opening, participants=[{"employee_id": self.control.pk, "role_code": "CONTROL"}])
        self.assertEqual(two_employments.exception.staffing_review["issues"][0]["code"], "EMPLOYMENT_MULTIPLE")

    def test_transfer_requires_reconfirmation_and_preserves_original_publication_and_replays(self):
        shift = self._plan()
        first = self._publish(shift)
        frozen = first.items.get().published_snapshot
        old_job = frozen["staffing_review"]["participants"][0]["assignment_id"]
        # 复核以有效任职为依据，HR 岗位变动不替换 PM 主播角色。
        job = transfer_assignment(
            employment_id=self.host.latest_employment_id, effective_on=self.today,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="新运营岗位", employment_type_code="PART_TIME"),
        )
        state = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual(state["issues"][0]["code"], "ASSIGNMENT_CHANGED")
        self.assertEqual(state["participants"][0]["assignment_id"], job.pk)
        with self.assertRaises(StaffingReviewError):
            self._publish(shift, base=1)
        self.assertEqual(self._publish(shift).pk, first.pk)
        self.assertEqual(self._plan().pk, shift.pk)

        review = {"shift_id": shift.pk, "base_revision_no": 1, "fingerprint": state["fingerprint"], "reason": "核对新岗位后保留主播角色"}
        change = review_shift_staffing(**review)
        self.assertEqual(review_shift_staffing(**review).pk, change.pk)
        shift.refresh_from_db()
        self.assertEqual((shift.current_revision_no, shift.status_code), (2, Shift.Status.DRAFT))
        self.assertEqual(shift.participants.get().role_code, "HOST")
        current = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual(current["status_code"], "CLEAR")
        second = self._publish(shift, base=1)
        self.assertEqual(first.items.get().published_snapshot, frozen)
        self.assertNotEqual(old_job, job.pk)
        latest = second.items.get().published_snapshot["staffing_review"]
        self.assertEqual((latest["mode"], latest["reason"], latest["participants"][0]["assignment_id"]),
                         ("RECONFIRMED", review["reason"], job.pk))
        leave_employment(employment_id=self.host.latest_employment_id, left_on=self.today + timedelta(days=1))
        self.assertEqual(get_shift_staffing_reviews([shift])[shift.pk]["status_code"], "CLEAR")

    def test_same_employee_rehire_requires_current_source_digest_and_preserves_role(self):
        day = self.today + timedelta(days=2)
        shift = self._plan(day=day)
        old_employment_id = self.host.latest_employment_id
        first = self._publish(shift)
        leave_employment(employment_id=old_employment_id, left_on=self.today)
        state = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual((state["status_code"], state["fingerprint"]), ("BLOCKED", None))
        new = rehire_employee(
            employee_id=self.host.pk, hired_on=day - timedelta(days=1), employee_no="SCHEDULE.HOST.0004",
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="再入职岗位", employment_type_code="REGULAR"),
        )
        state = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual(state["issues"][0]["code"], "EMPLOYMENT_CHANGED")
        self.assertEqual(state["participants"][0]["employment_id"], new.pk)
        transfer_assignment(
            employment_id=new.pk, effective_on=day,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="第二岗位", employment_type_code="PART_TIME"),
        )
        request = {"shift_id": shift.pk, "base_revision_no": 1, "fingerprint": state["fingerprint"], "reason": "明确核对新任用"}
        with self.assertRaises(StaffingReviewError) as outdated:
            review_shift_staffing(**request)
        change = review_shift_staffing(**(request | {"fingerprint": outdated.exception.staffing_review["fingerprint"]}))
        self.assertEqual(change.after_snapshot["staffing_review"]["participants"][0]["employment_id"], new.pk)
        self.assertEqual(first.items.get().published_snapshot["staffing_review"]["participants"][0]["employment_id"], old_employment_id)

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_legacy_baseline_requires_review_and_replacement_and_cancellation_remain_available(self, _localdate):
        shift = self._plan()
        initial = shift.changes.get()
        initial.after_snapshot.pop("staffing_review")
        initial.save(update_fields=["after_snapshot"])
        review = get_shift_staffing_reviews([shift])[shift.pk]
        self.assertEqual(review["issues"][0]["code"], "LEGACY_BASELINE_MISSING")
        with self.assertRaises(StaffingReviewError):
            self._publish(shift)
        leave_employment(employment_id=self.host.latest_employment_id, left_on=self.today - timedelta(days=1))
        adjusted = revise_shift(shift_id=shift.pk, base_revision_no=1, participants=[{"employee_id": self.control.pk, "role_code": "CONTROL"}])
        self.assertEqual(adjusted.after_snapshot["staffing_review"]["participants"][0]["employee_id"], self.control.pk)
        shift.refresh_from_db()
        first = self._publish(shift)
        leave_employment(employment_id=self.control.latest_employment_id, left_on=self.today - timedelta(days=1))
        revise_shift(shift_id=shift.pk, base_revision_no=2, cancel=True, reason="确认临时停播")
        shift.refresh_from_db()
        cancelled = self._publish(shift, base=1)
        self.assertEqual(cancelled.items.get().published_snapshot["status_code"], Shift.Status.CANCELLED)
        self.assertEqual(first.items.get().published_snapshot["status_code"], Shift.Status.PUBLISHED)

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_pending_change_rechecks_staffing_at_approval_and_can_be_rejected(self, _localdate):
        day = self.today - timedelta(days=2)
        shift = self._plan(day=day)
        pending = revise_shift(shift_id=shift.pk, base_revision_no=1, planned_end_at=self._at(day, 13), reason="核对计划结束时刻")
        leave_employment(employment_id=self.host.latest_employment_id, left_on=day - timedelta(days=1))
        with self.assertRaises(StaffingReviewError):
            review_shift_change(change_id=pending.pk, approve=True)
        rejected = review_shift_change(change_id=pending.pk, approve=False, review_note="原任用无法覆盖")
        self.assertEqual(rejected.review_status_code, ShiftChange.Review.REJECTED)
        shift.refresh_from_db()
        self.assertEqual(shift.current_revision_no, 1)

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_revise_same_person_with_changed_source_requires_proposed_digest(self, _localdate):
        shift = self._plan()
        transfer_assignment(
            employment_id=self.host.latest_employment_id, effective_on=self.today,
            assignment=AssignmentDetails(department_id=self.department.pk, position_name="调班前新岗位", employment_type_code="PART_TIME"),
        )
        change = {"shift_id": shift.pk, "base_revision_no": 1, "planned_end_at": self._at(self.today, 14)}
        with self.assertRaises(StaffingReviewError) as missing:
            revise_shift(**change)
        review = missing.exception.staffing_review
        updated = revise_shift(**change, staffing_fingerprint=review["fingerprint"], staffing_reason="确认新版任职后延长班次")
        self.assertEqual(updated.after_snapshot["staffing_review"]["reason"], "确认新版任职后延长班次")
        self.assertEqual(updated.after_snapshot["staffing_review"]["mode"], "SHIFT_CHANGE")

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_history_review_does_not_overwrite_published_version_until_applied(self, _localdate):
        day = self.today - timedelta(days=2)
        shift = self._plan(day=day)
        with self.assertRaises(ValidationError):
            self._publish(shift, date_to=day + timedelta(days=7))
        release1 = self._publish(shift)
        self.assertEqual(self._publish(shift).id, release1.id)
        old = release1.items.get().published_snapshot
        self.assertEqual(old["status_code"], Shift.Status.PUBLISHED)
        with self.assertRaises(ValidationError):
            revise_shift(shift_id=shift.id, base_revision_no=1, planned_end_at=self._at(day, 13))
        pending = revise_shift(
            shift_id=shift.id, base_revision_no=1, planned_end_at=self._at(day, 13), reason="核对历史排班",
        )
        shift.refresh_from_db()
        self.assertEqual(shift.current_revision_no, 1)
        self.assertEqual(shift.status_code, Shift.Status.PUBLISHED)
        self.assertEqual(pending.review_status_code, ShiftChange.Review.PENDING)
        self.assertEqual(self._publish(shift).pk, release1.pk)
        with self.assertRaisesMessage(ValidationError, "待审改班"):
            self._publish(shift, base=1)
        review_shift_change(change_id=pending.id, approve=False, review_note="退回补充")
        pending2 = revise_shift(
            shift_id=shift.id, base_revision_no=1, planned_end_at=self._at(day, 14), reason="补充修改依据",
        )
        review_shift_change(change_id=pending2.id, approve=True, review_note="记录完整")
        shift.refresh_from_db()
        self.assertEqual(shift.status_code, Shift.Status.DRAFT)
        self.assertEqual(shift.current_revision_no, 3)
        self.assertEqual(shift.planned_end_at, self._at(day, 14))
        with self.assertRaises(ValidationError):
            self._publish(shift, base=1, revision=1)
        release2 = self._publish(shift, base=1)
        self.assertEqual(release2.items.get().shift_revision_no, 3)
        self.assertEqual(release1.items.get().published_snapshot, old)
        self.assertNotEqual(release2.items.get().published_snapshot["planned_end_at"], old["planned_end_at"])

    @patch("apps.pm.services.scheduling.timezone.localdate", return_value=today)
    def test_cancel_releases_tombstone_and_previous_day_or_old_limits(self, _localdate):
        yesterday = self.today - timedelta(days=1)
        shift = self._plan(day=yesterday)
        first = self._publish(shift)
        with self.assertRaises(ValidationError):
            revise_shift(shift_id=shift.id, base_revision_no=1, cancel=True)
        cancelled = revise_shift(shift_id=shift.id, base_revision_no=1, cancel=True, reason="昨天停播")
        self.assertEqual(cancelled.review_status_code, ShiftChange.Review.NOT_REQUIRED)
        with self.assertRaises(ValidationError):
            revise_shift(shift_id=shift.id, base_revision_no=1, cancel=True, reason="重复操作")
        shift.refresh_from_db()
        second = self._publish(shift, base=1)
        self.assertEqual(first.items.get().published_snapshot["status_code"], Shift.Status.PUBLISHED)
        self.assertEqual(second.items.get().published_snapshot["status_code"], Shift.Status.CANCELLED)
        self._plan(key="replacement", day=yesterday)
        old = self._plan(key="old", day=self.today - timedelta(days=4))
        with self.assertRaises(ValidationError):
            revise_shift(shift_id=old.id, base_revision_no=1, cancel=True, reason="已超过回改期")

    def test_notification_is_explicit_deduplicated_and_records_actual_attempts(self):
        release = self._publish(self._plan())
        self.assertFalse(release.notifications.exists())
        payload = {
            "release_id": release.id, "trigger_code": ScheduleNotification.Trigger.QUIET_60_MIN,
            "channel_code": "fixture", "recipient_key": "target-1", "scheduled_at": release.published_at,
        }
        notification = schedule_notification(**payload)
        self.assertEqual(schedule_notification(**payload).id, notification.id)
        with self.assertRaises(ValidationError):
            schedule_notification(**{**payload, "scheduled_at": release.published_at + timedelta(minutes=1)})
        failure = {
            "notification_id": notification.id, "attempt_no": 1,
            "status_code": ScheduleNotification.Status.FAILED, "last_error": "渠道暂不可用",
        }
        self.assertEqual(record_notification_result(**failure).attempt_count, 1)
        self.assertEqual(record_notification_result(**failure).attempt_count, 1)
        with self.assertRaises(ValidationError):
            record_notification_result(**{**failure, "last_error": "不同回执"})
        result = record_notification_result(
            notification_id=notification.id, attempt_no=2, status_code=ScheduleNotification.Status.SENT,
            sent_at=release.published_at, external_message_key="receipt-2",
        )
        self.assertEqual(result.status_code, ScheduleNotification.Status.SENT)
        self.assertIsNone(result.last_error)
        with self.assertRaises(ValidationError):
            record_notification_result(
                notification_id=notification.id, attempt_no=2, status_code=ScheduleNotification.Status.SUPERSEDED,
            )

    def test_preview_notification_history_and_receipts_remain_bound_to_release_and_project(self):
        shift = self._plan()
        first = self._publish(shift)
        second = self._publish(shift, base=1)
        history_url = f"/api/preview/schedule-releases/{first.pk}/notifications/"
        scope = f"?project_id={self.project.pk}"
        self.assertEqual(self.client.get(history_url + scope).status_code, 404)
        with override_settings(ROOT_URLCONF="apps.pm.tests.schedule_preview_urls", MBOSS_BUSINESS_PREVIEW=True):
            # 日期查询列出与所选业务日相交的发布链，同时保留原发布基线。
            response = self.client.get("/api/preview/shifts/", {
                "project_id": self.project.pk, "date_from": self.today.isoformat(), "date_to": self.today.isoformat(),
            })
            history = response.json()["release_history"]
            self.assertEqual([(row["id"], row["is_current"]) for row in history], [(second.pk, True), (first.pk, False)])
            self.assertEqual(self.client.get(history_url + scope, REMOTE_ADDR="192.0.2.5").status_code, 404)
            self.assertEqual(self.client.get(history_url, {"project_id": self.other_project.pk}).status_code, 404)

            scheduled = timezone.localtime(first.published_at).isoformat().split("+")[0]
            intent = {
                "trigger_code": "QUIET_60_MIN", "channel_code": "WECHAT", "recipient_key": "target-fixture",
                "scheduled_at": scheduled,
            }
            registered = self.client.post(history_url + scope, intent, content_type="application/json")
            self.assertEqual(registered.status_code, 201)
            notification = registered.json()
            repeated = self.client.post(history_url + scope, intent, content_type="application/json")
            self.assertEqual(repeated.json()["id"], notification["id"])
            self.assertEqual(notification["status_code"], "PENDING")
            changed = self.client.post(history_url + scope, intent | {"scheduled_at": "2027-11-11T09:30"},
                                       content_type="application/json")
            self.assertEqual(changed.status_code, 400)
            receipt_url = f"/api/preview/schedule-notifications/{notification['id']}/receipt/"
            failure = {"attempt_no": 1, "status_code": "FAILED", "last_error": "渠道已返回失败"}
            self.assertEqual(self.client.post(receipt_url, failure, content_type="application/json").status_code, 400)
            other_scope = f"?project_id={self.other_project.pk}"
            self.assertEqual(self.client.post(receipt_url + other_scope, failure, content_type="application/json").status_code, 404)
            failed = self.client.post(receipt_url + scope, failure, content_type="application/json").json()
            self.assertEqual((failed["status_code"], failed["attempt_count"], failed["last_error"]), ("FAILED", 1, "渠道已返回失败"))
            sent = {"attempt_no": 2, "status_code": "SENT", "sent_at": scheduled, "external_message_key": "receipt-fixture"}
            self.assertEqual(self.client.post(receipt_url + scope, sent | {"attempt_no": 1}, content_type="application/json").status_code, 400)
            self.assertEqual(self.client.post(receipt_url + scope, sent, content_type="application/json").status_code, 200)
            replacement = {"attempt_no": 2, "status_code": "SUPERSEDED"}
            self.assertEqual(self.client.post(receipt_url + scope, replacement, content_type="application/json").status_code, 400)

            snapshot = self.client.get(history_url + scope).json()
            self.assertEqual(snapshot["published_shifts"][0]["people"][0]["name"], self.host.full_name)
            self.assertEqual(snapshot["items"][0]["external_message_key"], "receipt-fixture")
            self.assertEqual(snapshot["items"][0]["release_id"], first.pk)
            other = self.client.get(f"/api/preview/schedule-releases/{second.pk}/notifications/" + scope).json()
            self.assertEqual(other["items"], [])
            distinct = self.client.post(history_url + scope, intent | {"trigger_code": "NEXT_DAY_1700"},
                                        content_type="application/json").json()
            replace_url = f"/api/preview/schedule-notifications/{distinct['id']}/receipt/" + scope
            replaced = self.client.post(replace_url, {"attempt_no": 0, "status_code": "SUPERSEDED"},
                                        content_type="application/json").json()
            self.assertEqual((replaced["status_code"], replaced["attempt_count"]), ("SUPERSEDED", 0))

