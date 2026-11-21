"""复核项目健康度的精确有效期、旧版及实际变化。"""

import re
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.project_lifecycle import revise_project


URL = "/api/preview/project-lifecycle/health-history/"
ZONE = ZoneInfo("Asia/Shanghai")
BEGIN = datetime(2026, 9, 1, 8, tzinfo=ZONE)


@override_settings(ROOT_URLCONF="apps.pm.tests.project_lifecycle_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
class ProjectHealthHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        dept = Department.objects.create(code="health-history", name="经营部")
        client = Client.objects.create(client_code="C2026090001", code_month=BEGIN.date(), sequence_no=1, name="样例客户",
                                       create_request_key="health-client", create_request_fingerprint="c" * 64)
        cls.project = Project.objects.create(
            client=client, department=dept, code_month=BEGIN.date(), starts_on=BEGIN.date(), sequence_no=1,
            project_code="P2026090001", name="样例品牌", create_request_key="health-project", create_request_fingerprint="p" * 64,
        )
        cls.original = cls.version(1, BEGIN)

    @classmethod
    def version(cls, number, start, *, end=None, health=None, reason=None):
        return ProjectVersion.objects.create(
            project=cls.project, revision_no=number, effective_from_at=start, effective_to_at=end,
            department=cls.project.department, department_name_snapshot=cls.project.department.name,
            project_name_snapshot=cls.project.name, project_status_code=Project.Status.ONGOING, health_code=health,
            change_reason=reason, recorded_at=timezone.now(),
        )

    def get(self, instant=None, **parameters):
        query = {"project_id": self.project.pk, **parameters}
        if instant:
            query["as_of"] = instant.replace(tzinfo=None).isoformat() if isinstance(instant, datetime) else instant
        name = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(name))):
            return self.client.get(URL, query)

    def test_query_uses_half_open_version_and_ignores_same_color_attribute_revision(self):
        yellow_at = BEGIN + timedelta(hours=1)
        renamed_at = yellow_at + timedelta(hours=1)
        red_at = renamed_at + timedelta(hours=1)
        cleared_at = red_at + timedelta(hours=1)
        yellow = revise_project(project_id=self.project.pk, expected_revision_no=1, effective_at=yellow_at,
                                health_code="YELLOW", change_reason="经营数据异常")
        renamed = revise_project(project_id=self.project.pk, expected_revision_no=2, effective_at=renamed_at,
                                 name="更名品牌", change_reason="仅改项目名称")
        red = revise_project(project_id=self.project.pk, expected_revision_no=3, effective_at=red_at,
                             health_code="RED", change_reason="亏损待复核")
        cleared = revise_project(project_id=self.project.pk, expected_revision_no=4, effective_at=cleared_at,
                                 health_code=None, change_reason="撤回原有标记")
        boundary = self.get(yellow_at).json()
        self.assertEqual((boundary["as_of_status"], boundary["as_of_version"]["id"], boundary["as_of_version"]["change_reason"]),
                         ("RECORDED", yellow.pk, "经营数据异常"))
        self.assertEqual(self.get(yellow_at - timedelta(microseconds=1)).json()["as_of_status"], "UNMARKED")
        self.assertEqual(self.get(renamed_at).json()["as_of_version"]["id"], renamed.pk)
        self.assertEqual(self.get(BEGIN - timedelta(days=1)).json()["as_of_status"], "BEFORE_PROJECT")
        self.assertEqual(self.get(BEGIN - timedelta(minutes=1)).json()["as_of_status"], "HISTORY_MISSING")
        self.assertEqual(self.get(cleared_at).json()["as_of_status"], "UNMARKED")
        self.assertEqual([(row["id"], row["previous_health_code"], row["health_code"]) for row in boundary["items"]], [
            (cleared.pk, "RED", None), (red.pk, "YELLOW", "RED"), (yellow.pk, None, "YELLOW"),
        ])
        with patch("apps.pm.services.project_health.PAGE_SIZE", 1):
            second = self.get(yellow_at, page=2).json()
            self.assertEqual((second["total_count"], second["page"], second["items"][0]["id"]), (3, 2, red.pk))
            self.assertEqual(self.get(yellow_at, page=4).json()["items"], [])

    def test_historical_gap_and_overlap_are_not_resolved_by_current_health(self):
        ProjectVersion.objects.filter(pk=self.original.pk).update(health_code="GREEN", effective_to_at=BEGIN + timedelta(hours=1))
        yellow = self.version(2, BEGIN + timedelta(hours=2), health="YELLOW", reason="补录新标记")
        after_gap = self.get(BEGIN + timedelta(hours=2)).json()
        self.assertEqual(after_gap["as_of_version"]["id"], yellow.pk)
        self.assertEqual([row["change_code"] for row in after_gap["items"]], ["GAP", "INITIAL"])
        self.assertIsNone(after_gap["items"][0]["previous_health_code"])
        missing = self.get(BEGIN + timedelta(minutes=90)).json()
        self.assertEqual((missing["as_of_status"], missing["as_of_version"]), ("HISTORY_MISSING", None))
        self.version(3, BEGIN + timedelta(hours=3), health="RED")
        overlap = self.get(BEGIN + timedelta(hours=4)).json()
        self.assertEqual((overlap["as_of_status"], overlap["as_of_version"]), ("HISTORY_AMBIGUOUS", None))
        self.assertEqual(self.get(BEGIN, project_id=2**63 - 1).status_code, 404)
        self.assertEqual(self.get("2026-09-01").status_code, 400)
        self.assertEqual(self.get(BEGIN, page=0).status_code, 400)
