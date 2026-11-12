"""品牌建档的目标、重试和事务回滚验收。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime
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
from apps.pm.services.projects import ProjectOpening, create_client, create_project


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
