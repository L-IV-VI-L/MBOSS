"""复核实播更正前的确切引用、历史状态和金额隔离。"""

from base64 import b64encode
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.attendance_models import AttendanceMonth
from apps.hr.models import Assignment, MemberPlan
from apps.hr.payroll_models import PayrollBatch, PayrollLine, PayrollRecord
from apps.hr.services.attendance import AttendanceEvidenceInput, AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.performance import confirm_member_plan, create_plan, create_plan_version
from apps.hr.services.performance_inputs import record_performance_input
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, MetricCapture, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import (
    confirm_metric_capture, confirm_performance_attribution, confirm_session_metric, record_metric_capture,
    record_performance_attribution, record_session_metric,
)
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, confirm_monthly_metric, record_live_participant, record_live_session,
    record_monthly_metric, record_project_member,
)
from apps.pm.services.operating_rollups import get_monthly_operating_rollup, record_operating_rollup
from apps.pm.services.violations import confirm_violation, confirm_violation_party, record_violation, record_violation_party


URL = "/api/preview/operating/live-reference-review/"
MONTH = date(2026, 11, 1)
DAY = date(2026, 11, 3)
END = date(2026, 12, 1)
START_AT = datetime(2026, 11, 3, 8, tzinfo=ZoneInfo("Asia/Shanghai"))
END_AT = START_AT + timedelta(hours=1)


@override_settings(
    ROOT_URLCONF="apps.pm.tests.live_correction_impact_preview_urls", MBOSS_BUSINESS_PREVIEW=True,
    MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"k" * 32).decode()},
)
class LiveReferenceReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        dept = Department.objects.create(code="live-review", name="经营部")
        assignment = AssignmentDetails(dept.pk, "主播", Assignment.EmploymentType.REGULAR)
        cls.job = hire_employee(full_name="主持样例", employee_no="REV001", hired_on=MONTH, assignment=assignment)
        other = hire_employee(full_name="场控样例", employee_no="REV002", hired_on=MONTH, assignment=assignment)
        client = Client.objects.create(client_code="C2026110001", code_month=MONTH, sequence_no=1, name="样例客户",
                                       create_request_key="live-review-client", create_request_fingerprint="a" * 64)
        for number in (1, 2):
            project = Project.objects.create(client=client, project_code=f"P202611{number:04d}", code_month=MONTH,
                                             sequence_no=number, name=f"品牌 {number}", department=dept, starts_on=MONTH,
                                             create_request_key=f"live-review-project-{number}", create_request_fingerprint="b" * 64)
            if number == 1:
                cls.project = project
            else:
                cls.other_project = project
        ProjectVersion.objects.create(project=cls.project, revision_no=1, effective_from_at=START_AT - timedelta(days=2),
                                      department=dept, department_name_snapshot=dept.name, project_name_snapshot=cls.project.name,
                                      project_status_code=Project.Status.ONGOING, recorded_at=timezone.now())
        room = LiveRoom.objects.create(room_code="review-room", name="影响核对直播间")
        cls.room = ProjectRoom.objects.create(project=cls.project, room=room, valid_from=MONTH,
                                              status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        cls.session = cls._session("live-review-first", START_AT, END_AT)
        cls.other_session = cls._session("live-review-second", END_AT, END_AT + timedelta(hours=1))
        cls.host_member = cls._member(cls.job.employee_id, "HOST")
        other_member = cls._member(other.employee_id, "CONTROL")
        cls.participant = cls._participant(cls.session, cls.host_member)
        cls.other_participant = cls._participant(cls.session, other_member)
        cls.other_session_participant = cls._participant(cls.other_session, cls.host_member)

    @classmethod
    def _session(cls, key, start, end):
        row = record_live_session(project_room_id=cls.room.pk, session_key=key, actual_start_at=start,
                                  actual_end_at=end, business_date=DAY)
        return confirm_live_session(row.pk)

    @classmethod
    def _member(cls, employee_id, role):
        return record_project_member(project_id=cls.project.pk, project_room_id=cls.room.pk, employee_id=employee_id,
                                     role_code=role, valid_from=MONTH)

    @staticmethod
    def _participant(session, member):
        row = record_live_participant(session_id=session.pk, employee_id=member.employee_id, role_code=member.role_code,
                                      member_id=member.pk, joined_at=session.actual_start_at, left_at=session.actual_end_at)
        return confirm_live_participant(row.pk)

    def _capture(self, key, *, participant=None, session=None):
        session = session or self.session
        row = record_metric_capture(
            project_id=self.project.pk, scope_code="SESSION" if participant is None else "PARTICIPANT",
            session_id=session.pk, live_participant_id=participant.pk if participant else None,
            captured_at=session.actual_end_at, reading_kind_code="INTERVAL",
            coverage_start_at=session.actual_start_at, coverage_end_at=session.actual_end_at,
            source_record_key=key, source_version_key="v1", gmv="100", ad_spend="10", gsv="42.123456",
        )
        return confirm_metric_capture(row.pk)

    def _attribution(self, interval, capture):
        row = record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=interval.pk,
            attribution_method_code="MANUAL", attributed_gmv="25", attributed_ad_spend="2",
            gsv_source_capture_id=capture.pk, attribution_note="已核对个人口径",
        )
        return confirm_performance_attribution(row.pk)

    def _attendance(self, key, participant):
        return record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=MONTH,
            source=AttendanceSource("MANUAL", key, "v1"), required_units="24", credited_units="20",
            unit_code=AttendanceMonth.Unit.DAY, evidence=[AttendanceEvidenceInput(
                DAY, AttendanceSource("PM", str(participant.pk), "v1"), live_participant_id=participant.pk,
            )], confirm=True,
        )

    def _performance(self, attribution):
        plan = create_plan(plan_code="review_perf", name="实播影响核对")
        version = create_plan_version(plan_id=plan.pk, valid_from=MONTH,
                                      input_schema=[{"code": "personal_gsv", "unit_code": "CNY", "value_type": "DECIMAL"}],
                                      parameter_values=[], expression={"kind": "input", "code": "personal_gsv"})
        binding = confirm_member_plan(version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk,
                                      role_code="HOST", valid_from=MONTH,
                                      samples=[{"inputs": {"personal_gsv": "42.123456"}, "expected": "42.12"}])
        adopted = record_performance_input(
            input_key="review-input", employee_id=self.job.employee_id, employment_id=self.job.pk,
            member_id=self.host_member.pk, member_plan_id=binding.pk, plan_version_id=version.pk,
            period_month=MONTH, business_period_start=MONTH, business_period_end=END,
            source_system_code="PM", source_record_key="review-perf", source_version_key="v1",
            attribution_ids=[attribution.pk], confirm=True,
        )
        return adopted, confirm_performance_result(calculate_performance_result(performance_input_id=adopted.pk).pk)

    def _get(self, **selections):
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            return self.client.get(URL, {"project_id": self.project.pk, "session_id": self.session.pk, **selections})

    def _groups(self, **selections):
        response = self._get(**selections)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return {group["kind"]: group for group in response.json()["groups"]}

    def test_exact_attendance_performance_and_payroll_paths_deduplicate_without_amounts(self):
        capture = self._capture("review-room")
        own = self._capture("review-host", participant=self.participant)
        other = self._capture("review-controller", participant=self.other_participant)
        interval = record_session_metric(session_id=self.session.pk, interval_start_at=START_AT, interval_end_at=END_AT,
                                         end_capture_id=capture.pk)
        interval = confirm_session_metric(interval.pk)
        attribution = self._attribution(interval, own)
        attendance = self._attendance("review-other", self.other_session_participant)
        own_attendance = record_attendance_month(
            employee_id=self.job.employee_id, employment_id=self.job.pk, period_month=MONTH,
            source=AttendanceSource("MANUAL", "review-adopted", "v2"), required_units="24", credited_units="20",
            unit_code=AttendanceMonth.Unit.DAY, evidence=[AttendanceEvidenceInput(
                DAY, AttendanceSource("PM", str(self.participant.pk), "v1"), live_participant_id=self.participant.pk,
            )], supersedes_id=attendance.pk, adjustment_reason="实播证明更正", confirm=True,
        )
        adopted, result = self._performance(attribution)
        batch = PayrollBatch.objects.create(batch_code="review-payroll", batch_kind_code=PayrollBatch.Kind.REGULAR,
                                             period_month=MONTH, business_period_start=MONTH, business_period_end=END,
                                             calculation_version="review")
        payroll = PayrollRecord.objects.create(batch=batch, employee=self.job.employee, employment=self.job,
                                                attendance_month=own_attendance, employee_name_snapshot="不应显示的姓名",
                                                employee_no_snapshot=self.job.employee_no)
        PayrollLine.objects.create(payroll_record=payroll, line_no=1, line_code="PERFORMANCE", performance_item=result,
                                   source_snapshot={"gross": "10983.23"})
        groups = self._groups()
        capture_group = groups["METRIC_CAPTURE"]
        self.assertEqual((capture_group["total_count"], capture_group["direct_count"], capture_group["traceable_count"]), (3, 1, 2))
        self.assertCountEqual([item["id"] for item in capture_group["items"]], [capture.pk, own.pk, other.pk])
        self.assertCountEqual([item["label"] for item in capture_group["items"]], ["review-room", "review-host", "review-controller"])
        self.assertEqual(groups["SESSION_METRIC"]["items"][0]["id"], interval.pk)
        self.assertEqual(groups["PERFORMANCE_ATTRIBUTION"]["items"][0]["relation"], "TRACEABLE")
        self.assertEqual([item["id"] for item in groups["ATTENDANCE"]["items"]], [own_attendance.pk])
        self.assertEqual(groups["ATTENDANCE"]["items"][0]["status_code"], "CONFIRMED")
        self.assertEqual(groups["PERFORMANCE_INPUT"]["items"][0]["source_ids"], {"matched_attribution_id": attribution.pk})
        self.assertEqual(groups["PERFORMANCE_RESULT"]["items"][0]["source_ids"], {"performance_input_id": adopted.pk})
        pay_group = groups["PAYROLL"]
        self.assertEqual(pay_group["total_count"], 1)
        self.assertEqual(pay_group["items"][0]["source_ids"], {
            "matched_attendance_id": own_attendance.pk, "matched_performance_item_id": result.pk,
        })
        self.assertEqual(pay_group["items"][0]["period_month"], MONTH.isoformat())
        serialized = self._get().content.decode()
        for private in ("10983.23", "42.123456", "不应显示的姓名", "source_snapshot", "ciphertext", "adopted_value"):
            self.assertNotIn(private, serialized)

        scoped = self._groups(participant_id=self.participant.pk)
        self.assertEqual([item["id"] for item in scoped["METRIC_CAPTURE"]["items"]], [own.pk])
        self.assertEqual(scoped["SESSION_METRIC"]["total_count"], 0)
        self.assertEqual(scoped["PERFORMANCE_ATTRIBUTION"]["items"][0]["relation"], "DIRECT")
        self.assertEqual(scoped["ATTENDANCE"]["items"][0]["relation"], "DIRECT")
        self.assertEqual(scoped["PAYROLL"]["total_count"], 1)
        self.assertEqual(self._groups(participant_id=self.other_participant.pk)["PAYROLL"]["total_count"], 0)

    def test_violation_scope_read_only_and_exact_lookup_errors(self):
        issue = confirm_violation(record_violation(
            project_id=self.project.pk, session_id=self.session.pk, occurred_at=START_AT,
            source_record_key="review-violation", source_version_key="v1", level_code="1", description="人工核对违规",
        ).pk)
        party = confirm_violation_party(record_violation_party(
            violation_id=issue.pk, employee_id=self.job.employee_id, live_participant_id=self.participant.pk,
            responsibility_code="PRIMARY", responsibility_note="人工核对责任",
        ).pk)
        groups = self._groups()
        self.assertEqual(groups["VIOLATION"]["items"][0]["id"], issue.pk)
        self.assertEqual(groups["VIOLATION_PARTY"]["items"][0]["relation"], "TRACEABLE")
        scoped = self._groups(participant_id=self.participant.pk)
        self.assertEqual(scoped["VIOLATION"]["total_count"], 0)
        self.assertEqual(scoped["VIOLATION_PARTY"]["items"][0]["id"], party.pk)
        self.assertEqual(scoped["VIOLATION_PARTY"]["items"][0]["relation"], "DIRECT")
        self.assertEqual(self._get(participant_id=self.other_session_participant.pk).status_code, 404)
        self.assertEqual(self._get(project_id=self.other_project.pk).status_code, 404)
        self.assertEqual(self._get(participant_id="").status_code, 400)
        with patch.dict(settings.DATABASES["default"], NAME="mboss_model_test_0123456789ab"):
            response = self.client.get(URL, {"project_id": self.project.pk, "session_id": self.session.pk},
                                       REMOTE_ADDR="192.0.2.5")
        self.assertEqual(response.status_code, 404)

    def test_item_cap_keeps_exact_counts_and_retains_record_states(self):
        MetricCapture.objects.bulk_create([
            MetricCapture(
                project=self.project, project_room=self.room, session=self.session,
                live_participant=self.participant if index % 2 else None,
                capture_key=f"cap-{index}", source_system_code="MANUAL", source_record_key=f"cap-{index}",
                source_version_key="v1", source_fingerprint="c" * 64,
                scope_code="PARTICIPANT" if index % 2 else "SESSION", business_date=DAY,
                captured_at=END_AT, reading_kind_code="SNAPSHOT",
            )
            for index in range(55)
        ])
        group = self._groups()["METRIC_CAPTURE"]
        self.assertEqual((group["total_count"], group["direct_count"], group["traceable_count"]), (55, 28, 27))
        self.assertEqual(len(group["items"]), 50)
        self.assertTrue(all(row["status_code"] == "DRAFT" for row in group["items"]))

    def test_only_confirmed_monthly_rollup_versions_that_adopt_exact_session_and_intervals_match(self):
        def interval(session, key):
            capture = self._capture(key, session=session)
            metric = record_session_metric(session_id=session.pk, interval_start_at=session.actual_start_at,
                                           interval_end_at=session.actual_end_at, end_capture_id=capture.pk)
            return confirm_session_metric(metric.pk)

        def rollup(key):
            context = get_monthly_operating_rollup(project_id=self.project.pk, period_month=MONTH)
            return record_operating_rollup(
                project_id=self.project.pk, period_month=MONTH, project_version_id=self.session.project_version_id,
                rollup_token=context["rollup_token"], source_record_key=key, review_reference="人工核对区间依据",
            )

        own_interval = interval(self.session, "review-rollup-interval")
        interval(self.other_session, "review-rollup-other-interval")
        confirmed = confirm_monthly_metric(rollup("review-rollup-confirmed").pk)
        manual = record_monthly_metric(
            project_id=self.project.pk, period_month=MONTH, project_version_id=self.session.project_version_id,
            source_system_code="MANUAL", source_record_key="review-rollup-manual", source_version_key="v1",
            source_line_key="ROOT", input_manifest=confirmed.input_manifest, live_duration_seconds=1234,
        )
        confirm_monthly_metric(manual.pk)

        later = self._session("review-rollup-later-session", END_AT + timedelta(hours=1), END_AT + timedelta(hours=2))
        later_interval = interval(later, "review-rollup-later-interval")
        draft = rollup("review-rollup-draft")

        with patch("apps.pm.services.live_reference_review.MONTHLY_READ_SIZE", 1):
            group = self._groups()["MONTHLY_METRIC"]
            self.assertEqual((group["total_count"], group["direct_count"], group["traceable_count"]), (1, 0, 1))
            self.assertEqual(group["items"], [{
                "id": confirmed.pk, "label": "品牌月度经营", "status_code": "CONFIRMED", "revision_no": confirmed.revision_no,
                "period_month": MONTH.isoformat(), "relation": "TRACEABLE", "source_ids": {"session_id": self.session.pk},
                "interval_ids": [own_interval.pk], "interval_count": 1,
            }])
            self.assertEqual(self._groups(session_id=later.pk)["MONTHLY_METRIC"]["total_count"], 0)
            self.assertNotIn("MONTHLY_METRIC", self._groups(participant_id=self.participant.pk))
            self.assertNotIn("MONTH_RESULT", self._groups())

            confirm_monthly_metric(draft.pk)
            later_group = self._groups(session_id=later.pk)["MONTHLY_METRIC"]
            self.assertEqual(later_group["total_count"], 1)
            self.assertEqual(later_group["items"][0]["id"], draft.pk)
            self.assertEqual(later_group["items"][0]["interval_ids"], [later_interval.pk])
            self.assertEqual(self._groups()["MONTHLY_METRIC"]["total_count"], 2)
