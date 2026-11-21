"""员工项目角色历史保留原关系，任用仅用于期间对照。"""

from datetime import date
import re
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.services.employee_project_history import list_employee_project_history
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectMember, ProjectRoom


@override_settings(ROOT_URLCONF="apps.pm.tests.employee_project_history_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
class EmployeeProjectHistoryTests(TestCase):
    month = date(2026, 11, 1)
    as_of = date(2026, 11, 15)

    @classmethod
    def setUpTestData(cls):
        cls.employee = Employee.objects.create(full_name="多品牌角色样例")
        cls.other_employee = Employee.objects.create(full_name="同名多品牌角色样例")
        cls.first = cls.employment(cls.employee, 1, cls.month, date(2026, 11, 5))
        cls.second = cls.employment(cls.employee, 2, date(2026, 11, 10))
        cls.unrelated = cls.employment(cls.other_employee, 3, cls.month)
        cls.department = Department.objects.create(code="role-history", name="项目关系历史部")
        cls.client_record = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1, name="角色样例客户",
            create_request_key="role-history-client", create_request_fingerprint="a" * 64,
        )
        cls.brand = cls.project(1)
        cls.second_brand = cls.project(2)
        cls.first_room = cls.room_link(cls.brand, 1)
        cls.second_room = cls.room_link(cls.brand, 2)

    @classmethod
    def employment(cls, employee, number, start, end=None):
        return Employment.objects.create(employee=employee, employee_no=f"ROLE.HIST.{number:04}", episode_no=number,
                                         hired_on=start, left_on=end, status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now())

    @classmethod
    def project(cls, number, **changes):
        return Project.objects.create(
            client=cls.client_record, department=cls.department, code_month=cls.month, sequence_no=number,
            project_code=f"P202611{number:04}", name=f"角色品牌 {number}",
            create_request_key=f"role-history-brand-{number}", create_request_fingerprint="b" * 64,
            starts_on=cls.month, **changes,
        )

    @classmethod
    def room_link(cls, project, number, *, end=None, status=ConfirmationStatus.CONFIRMED):
        room = LiveRoom.objects.create(room_code=str(number), name=f"{number} 号角色直播间")
        return ProjectRoom.objects.create(project=project, room=room, valid_from=cls.month, valid_to=end,
                                          status_code=status, confirmed_at=timezone.now() if status == ConfirmationStatus.CONFIRMED else None)

    def _role(self, project, *, start=None, end=None, room=None, employee=None, code="HOST", status=ConfirmationStatus.CONFIRMED):
        return ProjectMember.objects.create(
            employee=employee or self.employee, project=project, project_room=room, role_code=code,
            role_name_snapshot={"HOST": "主播", "MANAGER": "部门经理", "CONTROL": "场控"}[code],
            valid_from=start or self.month, valid_to=end, status_code=status,
            confirmed_at=timezone.now() if status == ConfirmationStatus.CONFIRMED else None,
        )

    def _list(self, job=None, **options):
        return list_employee_project_history(employee_id=self.employee.pk, employment_id=(job or self.first).pk,
                                             as_of=self.as_of, **options)

    def test_same_employee_keeps_room_roles_and_employment_overlap_separate(self):
        old_host = self._role(self.brand, room=self.first_room, end=date(2026, 11, 5))
        last_day = self._role(self.brand, room=self.first_room, start=date(2026, 11, 5), end=date(2026, 11, 6))
        control = self._role(self.brand, room=self.first_room, code="CONTROL")
        another_room = self._role(self.brand, room=self.second_room, start=self.second.hired_on)
        manager = self._role(self.second_brand, code="MANAGER")
        staffing = self._role(self.brand)
        self._role(self.brand, employee=self.other_employee)

        result = self._list()
        self.assertEqual(result["employee"]["id"], self.employee.pk)
        self.assertEqual(result["employment"]["employee_no"], self.first.employee_no)
        rows = {item["relationship_id"]: item for item in result["items"]}
        self.assertEqual(set(rows), {old_host.pk, last_day.pk, control.pk, another_room.pk, manager.pk, staffing.pk})
        self.assertEqual(rows[old_host.pk]["employment_overlap"], {"from": self.month, "through": date(2026, 11, 4)})
        self.assertEqual(rows[last_day.pk]["employment_overlap"], {"from": self.first.left_on, "through": self.first.left_on})
        self.assertIsNone(rows[another_room.pk]["employment_overlap"])
        self.assertEqual(rows[control.pk]["project_room_id"], self.first_room.pk)
        self.assertEqual(rows[another_room.pk]["project_room_id"], self.second_room.pk)
        self.assertEqual(rows[manager.pk]["scope_code"], "PROJECT_MANAGEMENT")
        self.assertEqual(rows[staffing.pk]["scope_code"], "PROJECT_STAFFING")
        self.assertEqual({item["relationship_id"] for item in self._list(window="SELECTED")["items"]}, set(rows) - {another_room.pk})
        self.assertEqual({item["relationship_id"] for item in self._list(self.second, window="SELECTED")["items"]},
                         {control.pk, another_room.pk, manager.pk, staffing.pk})
        self.assertIsNone(self._list(self.unrelated))

    def test_current_state_checks_confirmed_scope_and_inclusive_brand_end(self):
        expired_room = self.room_link(self.brand, 3, end=self.as_of)
        pending_room = self.room_link(self.brand, 4, status=ConfirmationStatus.DRAFT)
        last_day_brand = self.project(3, ends_on=self.as_of, status_code=Project.Status.ENDED)
        old_brand = self.project(4, ends_on=date(2026, 11, 14), status_code=Project.Status.ENDED)
        expected = {
            self._role(self.brand, room=self.first_room).pk: "ACTIVE",
            self._role(self.brand, room=self.second_room, start=date(2026, 11, 18)).pk: "UPCOMING",
            self._role(self.brand, room=expired_room).pk: "ENDED",
            self._role(self.brand, room=pending_room).pk: "SCOPE_UNAVAILABLE",
            self._role(self.brand, code="CONTROL", status=ConfirmationStatus.DRAFT).pk: "UNCONFIRMED",
            self._role(self.brand, code="MANAGER", status=ConfirmationStatus.VOID).pk: "VOID",
            self._role(last_day_brand).pk: "ACTIVE",
            self._role(old_brand).pk: "ENDED",
            self._role(self.second_brand, room=self.first_room).pk: "SCOPE_UNAVAILABLE",
        }
        self.assertEqual({item["relationship_id"]: item["state_code"] for item in self._list()["items"]}, expected)

    def test_http_reads_page_beyond_old_limit_and_never_reads_private_payload(self):
        for number in range(3, 14):
            self._role(self.project(number))
        base = f"/api/preview/employee-profiles/{self.employee.pk}/project-roles/"
        args = {"employment_id": str(self.first.pk)}
        configured = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(configured))), patch(
            "apps.hr.services.employee_project_history.PAGE_SIZE", 10,
        ):
            with CaptureQueriesContext(connection) as queries:
                first = self.client.get(base, args)
            self.assertEqual((first.status_code, first.headers["Cache-Control"]), (200, "no-store"))
            self.assertEqual((first.json()["total"], len(first.json()["items"])), (11, 10))
            last = self.client.get(base, args | {"page": "2"})
            self.assertEqual((last.json()["page"], len(last.json()["items"])), (2, 1))
            self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
            self.assertFalse(any("hr_employee_private" in query["sql"] for query in queries))
            self.assertEqual(self.client.get(base, args | {"employment_id": str(self.unrelated.pk)}).status_code, 404)
            self.assertEqual(self.client.get(base, args | {"window": "UNRELATED"}).status_code, 400)
            self.assertEqual(self.client.get(base, args | {"page": "0"}).status_code, 400)
            self.assertEqual(self.client.post(base, args).status_code, 405)
            self.assertEqual(self.client.get(base, args, REMOTE_ADDR="192.0.2.12").status_code, 404)
