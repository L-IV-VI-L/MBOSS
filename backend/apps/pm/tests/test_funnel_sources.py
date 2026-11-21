"""验证漏斗原文、明确映射、历史及与普通经营来源隔离。"""

import json
import re
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.org.models import Department
from apps.pm.metrics_models import MetricCapture, MetricDefinition
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metrics import list_operating_reviews, record_session_metric
from apps.pm.services.operations import confirm_live_session, record_live_session


SOURCE = "/api/preview/operating/funnel-sources/"
DEFINITIONS = "/api/preview/operating/funnel-definitions/"
BUSINESS_DAY = date(2026, 11, 8)
START = datetime(2026, 11, 8, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
END = START + timedelta(hours=1)


@override_settings(ROOT_URLCONF="apps.pm.tests.operating_preview_urls", MBOSS_BUSINESS_PREVIEW=True)
class FunnelSourceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="funnel", name="经营部")
        month = BUSINESS_DAY.replace(day=1)
        client = Client.objects.create(client_code="C2026110001", code_month=month, sequence_no=1, name="样例客户",
                                       create_request_key="funnel-client", create_request_fingerprint="c" * 64)
        cls.project, cls.other_project = [Project.objects.create(
            client=client, department=department, code_month=month, starts_on=month, sequence_no=index,
            project_code=f"P202611{index:04d}", name=f"品牌 {index}", create_request_key=f"funnel-project-{index}",
            create_request_fingerprint="p" * 64,
        ) for index in (1, 2)]
        ProjectVersion.objects.create(project=cls.project, revision_no=1, effective_from_at=START - timedelta(days=1),
                                      department=department, department_name_snapshot=department.name, project_name_snapshot=cls.project.name,
                                      project_status_code=Project.Status.ONGOING, recorded_at=timezone.now())
        room = LiveRoom.objects.create(room_code="funnel-room", name="来源直播间")
        cls.room = ProjectRoom.objects.create(project=cls.project, room=room, valid_from=month,
                                              status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        cls.session = confirm_live_session(record_live_session(
            project_room_id=cls.room.pk, session_key="funnel-session", business_date=BUSINESS_DAY, actual_start_at=START, actual_end_at=END,
        ).pk)

    def call(self, method, url, data=None, **extra):
        database = settings.DATABASES["default"]["NAME"]
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(database))):
            if method == "GET":
                return self.client.get(url, data or {}, **extra)
            return self.client.post(url, json.dumps(data, ensure_ascii=False), content_type="application/json", **extra)

    def definition(self, **fields):
        payload = {"metric_code": "funnel_viewers", "name": "来源观看人数", "unit_code": "PERSON", "value_kind_code": "INTEGER",
                   "definition_version": "V1", "definition_text": "来源报送观看人数，按来源原值确认。", **fields}
        return self.call("POST", DEFINITIONS, payload)

    def data(self, **fields):
        return {"project_id": self.project.pk, "scope_code": "ROOM_DAY", "project_room_id": self.room.pk,
                "business_date": BUSINESS_DAY.isoformat(), "captured_at": END.replace(tzinfo=None).isoformat(),
                "source_record_key": "funnel-source", "source_version_key": "V1", "source_reference": "来源原表第 1 页",
                "fields": [{"raw_label": "漏斗原表字段 B", "raw_value": " 12.5% ", "raw_unit": "%"},
                           {"raw_label": "漏斗原表字段 B", "raw_value": "", "raw_unit": ""}], **fields}

    def test_unmapped_evidence_can_be_saved_and_revised_with_real_definition_and_explicit_zero(self):
        definition = self.definition()
        self.assertEqual(definition.status_code, 201, definition.content)
        definition_id = definition.json()["id"]
        original = self.call("POST", SOURCE, self.data())
        self.assertEqual(original.status_code, 201, original.content)
        saved = original.json()
        self.assertEqual(saved["status_code"], "INCOMPLETE")
        self.assertEqual([field["mapping_status"] for field in saved["fields"]], ["UNMAPPED", "UNMAPPED"])
        self.assertEqual([field["raw_value"] for field in saved["fields"]], [" 12.5% ", ""])
        self.assertEqual(self.call("POST", SOURCE, self.data()).json()["id"], saved["id"])
        self.assertEqual(self.call("POST", f"{SOURCE}{saved['id']}/confirm/", {"project_id": self.project.pk}).status_code, 400)
        self.assertEqual(list_operating_reviews(project_id=self.project.pk, limit=30), [])

        updates = self.data(source_version_key="V2", supersedes_id=saved["id"], correction_reason="复核原表字段并补录定义",
                            fields=[{"raw_label": "观看人数", "raw_value": "000", "raw_unit": "人",
                                     "metric_definition_id": definition_id, "value": "0"}, self.data()["fields"][0]])
        revision = self.call("POST", SOURCE, updates)
        self.assertEqual(revision.status_code, 201, revision.content)
        revision_id = revision.json()["id"]
        self.assertEqual(revision.json()["status_code"], "DRAFT")
        self.assertTrue(revision.json()["can_confirm"])
        confirmed = self.call("POST", f"{SOURCE}{revision_id}/confirm/", {"project_id": self.project.pk}).json()
        self.assertEqual((confirmed["status_code"], confirmed["supersedes_id"], confirmed["revision_no"]), ("CONFIRMED", saved["id"], 2))
        self.assertEqual((confirmed["fields"][0]["mapping_status"], confirmed["fields"][0]["raw_value"], confirmed["fields"][0]["value"]),
                         ("MAPPED", "000", "0"))
        self.assertEqual(confirmed["fields"][0]["metric_definition"]["definition_version"], "V1")
        self.assertEqual(confirmed["fields"][1]["mapping_status"], "UNMAPPED")
        self.assertTrue(confirmed["is_current"])
        self.assertEqual(self.call("POST", SOURCE, updates).json()["id"], revision_id)
        self.assertEqual(self.call("POST", SOURCE, updates | {"source_reference": "同版本不同依据"}).status_code, 400)
        self.assertEqual(self.call("POST", SOURCE, updates | {"source_version_key": "V3", "business_date": "2026-11-09"}).status_code, 400)
        query = {"project_id": self.project.pk}
        old = self.call("GET", f"{SOURCE}{saved['id']}/", query).json()
        self.assertEqual([field["raw_value"] for field in old["fields"]], [" 12.5% ", ""])
        self.assertFalse(old["can_correct"])
        self.assertEqual([row["id"] for row in self.call("GET", SOURCE, query).json()["items"]], [revision_id, saved["id"]])
        self.assertEqual(self.call("GET", f"{SOURCE}{saved['id']}/", {"project_id": self.other_project.pk}).status_code, 404)
        self.assertEqual(MetricCapture.objects.count(), 2)

    def test_funnel_evidence_never_enters_ordinary_scope_and_whitelist_rejects_bad_values(self):
        self.assertEqual(self.definition(metric_code="gsv").status_code, 400)
        self.assertEqual(self.definition(definition_text=" ").status_code, 400)
        definition = self.definition().json()
        self.assertEqual(self.call("GET", DEFINITIONS).json()["items"], [definition])
        self.assertEqual(MetricDefinition.objects.get(pk=definition["id"]).aggregation_code, "UNRESOLVED")
        mapped = {"raw_label": "观看人数", "raw_value": "1", "metric_definition_id": definition["id"], "value": "1"}
        for fields in ([], [mapped] * 51, [mapped, mapped], [mapped | {"value": "1.5"}], [mapped | {"scope": "SESSION"}],
                       [{"raw_label": "未定义却给值", "value": "12"}]):
            self.assertEqual(self.call("POST", SOURCE, self.data(fields=fields)).status_code, 400)
        self.assertFalse(MetricCapture.objects.exists())
        session_scope = self.data(scope_code="SESSION", session_id=self.session.pk, fields=[mapped], confirm=True)
        session_scope.pop("project_room_id")
        session_scope.pop("business_date")
        source = self.call("POST", SOURCE, session_scope)
        self.assertEqual(source.status_code, 201, source.content)
        identifier = source.json()["id"]
        query = {"project_id": self.project.pk}
        self.assertEqual(self.call("GET", "/api/preview/operating/", query).json()["captures"], [])
        self.assertEqual(self.call("GET", "/api/preview/operating/session-choices/", query | {"session_id": self.session.pk}).json()["captures"], [])
        self.assertEqual(self.call("POST", f"/api/preview/metric-captures/{identifier}/confirm/", query).status_code, 404)
        with self.assertRaises(ValidationError):
            record_session_metric(session_id=self.session.pk, interval_start_at=START, interval_end_at=END, end_capture_id=identifier)
        self.assertEqual(self.call("GET", SOURCE, query, REMOTE_ADDR="192.0.2.5").status_code, 404)
