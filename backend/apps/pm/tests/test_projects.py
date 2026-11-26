"""品牌建档的目标、重试和事务回滚验收。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import CodeSequence, LiveRoom, MonthlyTarget, Project, ProjectMember
from apps.pm.services.member_limits import ProjectLimitReached
from apps.pm.services.operations import record_project_member
from apps.pm.services.project_lifecycle import replace_project_rooms
from apps.pm.services.projects import ProjectOpening, create_client, create_project


def capacity_projects(opening, count):
    """准备互相独立的品牌，避免项目建档的直播间独占校验干扰人数边界。"""
    return [Project.objects.create(project_code=f"CAP-{n}", name=f"品牌{n}", client_id=opening.client_id,
        department_id=opening.department_id, starts_on=opening.starts_on, code_month=opening.target_month,
        sequence_no=n, create_request_key=f"cap-{n}", create_request_fingerprint="c"*64) for n in range(101,101+count)]


class ProjectOpeningTests(TestCase):
    def setUp(self):
        department = Department.objects.create(code="operations", name="运营部")
        leader = Employee.objects.create(full_name="测试负责人")
        host = Employee.objects.create(full_name="测试主播")
        rooms = [
            LiveRoom.objects.create(room_code=number, name=f"{number} 号直播间")
            for number in ("1", "2")
        ]
        client = create_client(request_key="open-customer", name="样例客户")
        today = timezone.localdate()
        self.opening = ProjectOpening(
            client_id=client.pk, department_id=department.pk, name="样例品牌项目",
            starts_on=today, target_month=today.replace(day=1),
            room_ids=tuple(room.pk for room in rooms), leader_id=leader.pk, host_ids=(host.pk,),
            target_gsv="123456.789012", target_settlement="23000.00", target_roi="0",
            base_service_fee="3000.00", commission_rate="0.025",
        )

    def test_project_creation_rolls_back_if_one_host_would_join_an_eleventh_brand(self):
        for project in capacity_projects(self.opening, 10):
            record_project_member(project_id=project.pk, employee_id=self.opening.host_ids[0],
                                  role_code="MANAGER", valid_from=self.opening.starts_on)
        with self.assertRaises(ProjectLimitReached):
            create_project(request_key="too-many", opening=self.opening)
        self.assertFalse(Project.objects.filter(create_request_key="too-many").exists())
        self.assertFalse(CodeSequence.objects.filter(code_kind=CodeSequence.Kind.PROJECT).exists())
        self.assertFalse(LiveRoom.objects.first().project_links.exists())

    def test_create_project_and_monthly_targets_once(self):
        project = create_project(request_key="open-project", opening=self.opening)
        replay = create_project(
            request_key="open-project",
            opening=replace(self.opening, room_ids=self.opening.room_ids[::-1], target_roi="0.000000"),
        )
        self.assertEqual(project.pk, replay.pk)
        self.assertEqual(project.project_code, f"P{self.opening.target_month:%Y%m}0001")
        self.assertEqual(project.versions.get().department_name_snapshot, "运营部")
        self.assertEqual(project.room_links.count(), 2)
        self.assertEqual(project.members.filter(project_room__isnull=True).count(), 2)
        self.assertEqual(project.terms_versions.get().commission_rate, Decimal("0.025"))
        target = project.monthly_targets.get()
        self.assertEqual(target.target_gsv, Decimal("123456.789012"))
        self.assertEqual(target.target_roi, Decimal("0"))
        self.assertEqual(target.original_budget_payload["source"], "MANUAL")

    def test_failure_during_target_write_rolls_back_project_and_sequence(self):
        with patch.object(MonthlyTarget.objects, "create", side_effect=ValidationError("目标写入失败")):
            with self.assertRaisesMessage(ValidationError, "目标写入失败"):
                create_project(request_key="open-project", opening=self.opening)
        self.assertFalse(Project.objects.exists())
        self.assertFalse(ProjectMember.objects.exists())
        self.assertFalse(CodeSequence.objects.filter(code_kind=CodeSequence.Kind.PROJECT).exists())
        recovered = create_project(request_key="open-project", opening=self.opening)
        self.assertEqual(recovered.sequence_no, 1)

    def test_resubmit_after_month_end_preserves_original_period(self):
        draft = replace(self.opening, target_month=date(2026, 12, 1))
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 31, 15, 59, tzinfo=UTC)):
            project = create_project(request_key="open-project", opening=draft)
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 31, 16, 1, tzinfo=UTC)):
            replay = create_project(request_key="open-project", opening=draft)
            with self.assertRaisesMessage(ValidationError, "本月目标月份"):
                create_project(request_key="new-project", opening=draft)
        self.assertEqual(project.pk, replay.pk)
        self.assertEqual(project.monthly_targets.get().period_month, date(2026, 12, 1))

    def test_missing_target_and_request_content_change_are_rejected(self):
        with self.assertRaisesMessage(ValidationError, "结款目标"):
            create_project(request_key="open-project", opening=replace(self.opening, target_settlement=""))
        self.assertFalse(Project.objects.exists())
        create_project(request_key="open-project", opening=self.opening)
        with self.assertRaisesMessage(ValidationError, "不同内容"):
            create_project(request_key="open-project", opening=replace(self.opening, name="其他品牌"))
        self.assertEqual(Project.objects.count(), 1)

    def test_room_conflict_prefers_existing_project_and_allows_end_boundary(self):
        room, other_room = self.opening.room_ids
        start = self.opening.starts_on
        create_project(
            request_key="use-room", opening=replace(self.opening, room_ids=(room,), ends_on=start),
        )
        with self.assertRaisesMessage(ValidationError, "在所选期间已由其他项目使用"):
            create_project(request_key="same-room", opening=replace(self.opening, room_ids=(room,)))
        second = create_project(request_key="second-room", opening=replace(self.opening, room_ids=(other_room,)))
        with self.assertRaisesMessage(ValidationError, "在所选期间已由其他项目使用"):
            replace_project_rooms(project_id=second.pk, effective_on=start, room_ids=(room,), change_reason="碰撞")
        available = create_project(
            request_key="adjacent-room",
            opening=replace(self.opening, room_ids=(room,), starts_on=start + timedelta(days=1)),
        )
        self.assertEqual(available.room_links.get().valid_from, start + timedelta(days=1))


class ConcurrentClientOpeningTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_first_number_and_request_replay(self):
        barrier = Barrier(3)

        def submit(key):
            try:
                barrier.wait(timeout=10)
                return create_client(request_key=key, name=key).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(submit, ("customer-a", "customer-a", "customer-b")))
        self.assertEqual(results[0], results[1])
        self.assertNotEqual(results[1], results[2])
        self.assertEqual(CodeSequence.objects.get(code_kind=CodeSequence.Kind.CLIENT).last_value, 2)


class ConcurrentMemberCapacityTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_only_one_writer_can_use_the_last_brand_slot(self):
        ProjectOpeningTests.setUp(self)
        projects = capacity_projects(self.opening, 11)
        employee = self.opening.host_ids[0]
        for project in projects[:9]:
            record_project_member(project_id=project.pk, employee_id=employee, role_code="MANAGER",
                                  valid_from=self.opening.starts_on)
        barrier = Barrier(2)

        def claim(project):
            try:
                barrier.wait(timeout=10)
                record_project_member(project_id=project.pk, employee_id=employee, role_code="MANAGER",
                                      valid_from=self.opening.starts_on)
                return True
            except ProjectLimitReached:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(claim, projects[9:]), [True, False])
        self.assertEqual(ProjectMember.objects.filter(employee_id=employee).count(), 10)


class ConcurrentRoomClaimTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_new_project_and_transfer_accept_only_one_room_binding(self):
        ProjectOpeningTests.setUp(self)
        room, other_room = self.opening.room_ids
        existing = create_project(request_key="existing", opening=replace(self.opening, room_ids=(other_room,)))
        barrier = Barrier(2)

        def attempt(transfer):
            try:
                barrier.wait(timeout=10)
                if transfer:
                    replace_project_rooms(
                        project_id=existing.pk, effective_on=self.opening.starts_on, room_ids=(room,), change_reason="竞争换房",
                    )
                else:
                    create_project(request_key="new-project", opening=replace(self.opening, room_ids=(room,)))
                return True
            except ValidationError as exc:
                if "在所选期间已由其他项目使用" not in str(exc):
                    raise
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(attempt, (True, False)), [True, False])
        self.assertEqual(LiveRoom.objects.get(pk=room).project_links.count(), 1)
