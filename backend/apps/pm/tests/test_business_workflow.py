"""在隔离库联验品牌建档、直播间角色和 HR 方案适用。"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Assignment, MemberPlan
from apps.hr.services.employment import AssignmentDetails, get_roster, hire_employee
from apps.hr.services.performance import (
    confirm_member_plan,
    create_plan,
    create_plan_version,
    resolve_member_plan,
    trial_plan_version,
)
from apps.org.models import Department
from apps.pm.models import ConfirmationStatus, LiveRoom
from apps.pm.services.operations import (
    confirm_live_participant,
    confirm_live_session,
    confirm_monthly_metric,
    record_live_participant,
    record_live_session,
    record_monthly_metric,
    record_project_member,
)
from apps.pm.services.projects import ProjectOpening, create_client, create_project


class BusinessWorkflowTests(TestCase):
    def test_roster_brand_rooms_live_metrics_and_confirmed_plan(self):
        today = timezone.localdate()
        month = today.replace(day=1)
        department = Department.objects.create(code="test-business", name="代运营业务部")
        employment = hire_employee(
            full_name="样例主播", employee_no="EXAMPLE-HOST-001", hired_on=today,
            assignment=AssignmentDetails(department.pk, "主播", Assignment.EmploymentType.REGULAR),
        )
        self.assertEqual(get_roster(as_of=today).get().employee_id, employment.employee_id)
        customer = create_client(request_key="workflow-customer", name="样例客户")
        rooms = [
            LiveRoom.objects.create(room_code=number, name=f"{number} 号直播间")
            for number in ("1", "2")
        ]
        project = create_project(
            request_key="workflow-project",
            opening=ProjectOpening(
                client_id=customer.pk, department_id=department.pk, name="样例品牌 A",
                starts_on=today, room_ids=tuple(room.pk for room in rooms),
                leader_id=employment.employee_id, host_ids=(employment.employee_id,),
                target_month=month, target_gsv="10000", target_settlement="4000", target_roi="2.0",
                base_service_fee="1000", commission_rate="0.05",
            ),
        )
        first_room = project.room_links.get(room=rooms[0])
        second_room = project.room_links.get(room=rooms[1])
        first_role = record_project_member(
            project_id=project.pk, employee_id=employment.employee_id, role_code="HOST",
            valid_from=today, project_room_id=first_room.pk,
        )
        second_role = record_project_member(
            project_id=project.pk, employee_id=employment.employee_id, role_code="HOST",
            valid_from=today, project_room_id=second_room.pk,
        )
        self.assertNotEqual(first_role.pk, second_role.pk)

        starts_at = datetime.combine(today, time(10), tzinfo=timezone.get_default_timezone())
        ends_at = starts_at + timedelta(hours=1)
        live = record_live_session(
            project_room_id=first_room.pk, session_key="workflow-session-1",
            actual_start_at=starts_at, actual_end_at=ends_at, business_date=today,
        )
        confirm_live_session(live.pk)
        participant = record_live_participant(
            session_id=live.pk, employee_id=employment.employee_id, role_code="HOST",
            joined_at=starts_at, left_at=ends_at, member_id=first_role.pk, performance_share="1",
        )
        self.assertEqual(confirm_live_participant(participant.pk).status_code, ConfirmationStatus.CONFIRMED)
        metric = record_monthly_metric(
            project_id=project.pk, project_version_id=project.versions.get().pk, period_month=month,
            source_system_code="MANUAL", source_record_key="workflow-gsv", source_version_key="1",
            source_line_key="ROOT", live_duration_seconds=3600, input_manifest={"source": "样例经营台账"},
            final_gsv="10000.123456",
        )
        metric = confirm_monthly_metric(metric.pk)
        self.assertEqual(metric.final_gsv, Decimal("10000.123456"))
        self.assertIsNone(metric.total_gmv)

        plan = create_plan(plan_code="example_gsv", name="样例 GSV 计提")
        version = create_plan_version(
            plan_id=plan.pk, valid_from=today,
            input_schema=[{"code": "gsv", "value_type": "DECIMAL", "unit_code": "CNY"}],
            parameter_values=[{"code": "rate", "value_type": "DECIMAL", "unit_code": "RATIO", "value": "0.01"}],
            expression={"kind": "call", "operator": "MUL", "arguments": [
                {"kind": "input", "code": "gsv"}, {"kind": "parameter", "code": "rate"},
            ]},
        )
        # 使用独立样例确认方案能力。正式个人 GSV 仍从确认后的业务来源取得。
        trial_input = {"gsv": "9500.000001"}
        binding = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=first_room.pk,
            role_code="HOST", valid_from=today, samples=[{"inputs": trial_input, "expected": "95.00"}],
        )
        resolved = resolve_member_plan(
            scope_code=MemberPlan.Scope.ROOM, scope_id=first_room.pk, role_code="HOST", on_date=today,
        )
        self.assertEqual(resolved.pk, binding.pk)
        self.assertEqual(resolved.plan_version_id, version.pk)
        self.assertEqual(trial_plan_version(version_id=version.pk, inputs=trial_input), Decimal("95.00"))
