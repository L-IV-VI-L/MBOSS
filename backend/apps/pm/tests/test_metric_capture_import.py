"""用已确认的实播和实际参与验证 CSV 来源导入及既有确认链路。"""

from base64 import b64encode
import csv
import io
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import IntegrityError, connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from openpyxl import Workbook

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.metrics_models import MetricCapture
from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion
from apps.pm.services.metric_capture_import import (
    capture_import_columns, capture_import_template, commit_capture_import, preflight_capture_import,
)
from apps.pm.services.metrics import confirm_metric_capture, confirm_session_metric, record_metric_capture, record_session_metric
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member,
)
from apps.pm.tests import metric_capture_import_preview_urls as import_views


@override_settings(TIME_ZONE="Asia/Shanghai")
class MetricCaptureImportTests(TestCase):
    """覆盖实际来源编号、精度、预检只读、重试与事务回滚。"""

    @classmethod
    def setUpTestData(cls):
        month = date(2026, 11, 1)
        cls.start = datetime(2026, 11, 3, 22, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.end = cls.start + timedelta(hours=4)
        department = Department.objects.create(code="capture", name="经营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=month, sequence_no=1, create_request_key="csv-client",
            create_request_fingerprint="a" * 64, name="测试客户",
        )
        for index in (1, 2):
            project = Project.objects.create(
                client=client, project_code=f"P202611{index:04d}", code_month=month, sequence_no=index,
                create_request_key=f"csv-project-{index}", create_request_fingerprint="b" * 64,
                name=f"测试品牌{index}", department=department, starts_on=month,
            )
            ProjectVersion.objects.create(
                project=project, revision_no=1, effective_from_at=cls.start - timedelta(days=2), department=department,
                department_name_snapshot=department.name, project_name_snapshot=project.name,
                project_status_code=project.status_code, recorded_at=timezone.now(),
            )
            room = LiveRoom.objects.create(room_code=str(index), name=f"测试直播间{index}")
            link = ProjectRoom.objects.create(
                project=project, room=room, valid_from=month,
                status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
            )
            session = confirm_live_session(record_live_session(
                project_room_id=link.pk, session_key=f"csv-session-{index}", business_date=cls.start.date(),
                actual_start_at=cls.start, actual_end_at=cls.end,
            ).pk)
            if index == 1:
                cls.project, cls.room, cls.session = project, link, session
            else:
                cls.other_project, cls.other_session = project, session
        employee = Employee.objects.create(full_name="测试主播")
        member = record_project_member(
            project_id=cls.project.pk, employee_id=employee.pk, role_code="HOST",
            project_room_id=cls.room.pk, valid_from=month,
        )
        cls.participant = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=employee.pk, role_code="HOST", member_id=member.pk,
            joined_at=cls.start + timedelta(hours=1), left_at=cls.end, performance_share="1",
        ).pk)

    def row(self, key="源记录, 甲", **changes):
        local = lambda instant: instant.replace(tzinfo=None).isoformat()
        return {
            "session_id": self.session.pk, "live_participant_id": "", "reading_kind_code": "INTERVAL",
            "source_record_key": key, "source_version_key": "1", "source_line_key": "",
            "captured_at": local(self.end), "coverage_start_at": local(self.start), "coverage_end_at": local(self.end),
            "series_key": "", "gmv": "0", "gsv": "123.456789", "ad_spend": "",
            **changes,
        }

    def document(self, *rows, scope_code=None):
        template = capture_import_template(scope_code=scope_code)["csv"]
        content = io.StringIO(newline="")
        content.write(template)
        csv.DictWriter(content, fieldnames=template.strip().split(",")).writerows(rows)
        return "\ufeff" + content.getvalue()

    def preflight(self, *rows):
        return preflight_capture_import(project_id=self.project.pk, content=self.document(*rows))

    def commit(self, *rows):
        return commit_capture_import(project_id=self.project.pk, content=self.document(*rows))

    def room_day_row(self, key, **fields):
        row = self.row(key)
        del row["session_id"], row["live_participant_id"]
        return {
            **row, "project_room_id": self.room.pk, "business_date": self.start.date().isoformat(),
            "reading_kind_code": "CUMULATIVE", "series_key": "明确选择的累计序列", "gsv": "", "ad_spend": "0", **fields,
        }

    def test_room_day_standard_csv_checks_scope_and_links_cumulative_cross_midnight(self):
        counter_start = self.start - timedelta(hours=2)
        common = {"coverage_start_at": counter_start.replace(tzinfo=None).isoformat()}
        begin = self.room_day_row("房间日基线", **common, gmv="30.123456",
                                  captured_at=self.start.replace(tzinfo=None).isoformat(),
                                  coverage_end_at=self.start.replace(tzinfo=None).isoformat())
        finish = self.room_day_row("房间日末值", **common, gmv="100.123456")
        document = self.document(begin, finish, scope_code="ROOM_DAY")
        args = {"project_id": self.project.pk, "content": document, "scope_code": "ROOM_DAY"}
        with CaptureQueriesContext(connection) as queries:
            preview = preflight_capture_import(**args)
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in queries))
        self.assertEqual([row["scope_code"] for row in preview["rows"]], ["ROOM_DAY", "ROOM_DAY"])
        self.assertEqual([row["business_date"] for row in preview["rows"]], [self.start.date().isoformat()] * 2)
        self.assertTrue(preflight_capture_import(**(args | {"scope_code": None}))["errors"])
        self.assertNotIn("preview_token", preview)
        saved = commit_capture_import(**args)
        self.assertEqual(saved["new_count"], 2)
        ids = [row["id"] for row in saved["rows"]]
        self.assertEqual([row["id"] for row in commit_capture_import(**args)["rows"]], ids)
        baseline, terminal = (confirm_metric_capture(identifier) for identifier in ids)
        self.assertEqual((baseline.session_id, terminal.live_participant_id, terminal.business_date), (None, None, self.start.date()))
        self.assertEqual((terminal.gmv, terminal.gsv, terminal.ad_spend), (Decimal("100.123456"), None, Decimal(0)))
        interval = confirm_session_metric(record_session_metric(
            session_id=self.session.pk, interval_start_at=self.start, interval_end_at=self.end,
            baseline_capture_id=baseline.pk, end_capture_id=terminal.pk,
        ).pk)
        self.assertEqual((interval.gmv, interval.ad_spend, interval.gsv), (Decimal(70), Decimal(0), None))

    def test_room_day_mapped_csv_accepts_fixed_values_and_rejects_changed_scope_or_room_period(self):
        row = self.room_day_row("房间原表")
        source = self.original_document((row["source_record_key"], "100.123456", "", "忽略原表备注"))
        mapping = self.original_mapping(row | {"session_id": "unused"})
        mapping.pop("session_id")
        mapping.update(project_room_id={"value": str(self.room.pk)}, business_date={"value": row["business_date"]},
                       series_key={"value": row["series_key"]})
        args = {"project_id": self.project.pk, "scope_code": "ROOM_DAY", "content": source, "column_mapping": mapping}
        preview = preflight_capture_import(**args)
        self.assertEqual(preview["rows"][0]["project_room_id"], self.room.pk)
        self.assertEqual(preview["rows"][0]["mapped_values"], {"gmv": "100.123456", "gsv": None, "ad_spend": None})
        token = preview["preview_token"]
        changed_mapping = mapping | {"business_date": {"value": self.end.date().isoformat()}}
        blocked = commit_capture_import(**(args | {"column_mapping": changed_mapping}), preview_token=token)
        self.assertIn("重新预检", blocked["errors"][0])
        self.assertFalse(commit_capture_import(**(args | {"scope_code": "SESSION"}), preview_token=token)["committed"])
        self.assertFalse(MetricCapture.objects.exists())

        other_room = self.other_session.project_room_id
        mixed = self.document(row, row | {"project_room_id": other_room, "source_record_key": "品牌外房间"}, scope_code="ROOM_DAY")
        report = commit_capture_import(project_id=self.project.pk, scope_code="ROOM_DAY", content=mixed)
        self.assertFalse(report["committed"])
        self.assertEqual(report["rows"][1]["errors"][0]["field"], "project_room_id")
        self.assertFalse(MetricCapture.objects.exists())
        ProjectRoom.objects.filter(pk=self.room.pk).update(valid_to=self.start.date())
        report = commit_capture_import(**args, preview_token=token)
        self.assertFalse(report["committed"])
        self.assertIn("有效期", report["rows"][0]["errors"][0]["message"])
        self.assertFalse(MetricCapture.objects.exists())

    def test_room_day_workbook_uses_each_row_room_and_explicit_excel_business_date(self):
        other_link = ProjectRoom.objects.create(project=self.project, room=self.other_session.project_room.room,
                                               valid_from=self.start.date(), status_code=ConfirmationStatus.CONFIRMED,
                                               confirmed_at=timezone.now())
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "房间原表"
        worksheet.append(["月度房间读数"])
        worksheet.append(["房间关联", "业务日期", "来源编号", "GMV", "投放消耗", "原备注"])
        worksheet.append([self.room.pk, self.start.date(), "工作簿第一房间", 0, 1, "=1+1"])
        worksheet.append([other_link.pk, self.end.date(), "工作簿第二房间", None, 0, "=2+2"])
        with io.BytesIO() as stream:
            workbook.save(stream)
            data = b64encode(stream.getvalue()).decode("ascii")
        workbook.close()
        factory = RequestFactory()
        template = factory.get("/preview", {"scope_code": "ROOM_DAY"})
        self.assertTrue(json.loads(import_views.template.__wrapped__(template).content)["csv"].startswith("project_room_id,business_date,"))
        payload = {
            "project_id": self.project.pk, "scope_code": "ROOM_DAY", "workbook": {"data": data, "sheet": "房间原表", "header_row": 2},
            "column_mapping": {
                "project_room_id": {"column": 1}, "business_date": {"column": 2}, "source_record_key": {"column": 3},
                "gmv": {"column": 4}, "ad_spend": {"column": 5}, "reading_kind_code": {"value": "SNAPSHOT"},
                "source_version_key": {"value": "1"}, "captured_at": {"value": self.end.replace(tzinfo=None).isoformat()},
            },
        }

        def request(data, *, submit=False):
            response = import_views.workbook_import.__wrapped__(factory.post("/preview", data, content_type="application/json"), submit=submit)
            return json.loads(response.content)

        preview = request(payload)
        self.assertEqual([(row["line"], row["project_room_id"], row["business_date"]) for row in preview["rows"]], [
            (3, self.room.pk, self.start.date().isoformat()), (4, other_link.pk, self.end.date().isoformat()),
        ])
        self.assertFalse(MetricCapture.objects.exists())
        saved = request(payload | {"preview_token": preview["preview_token"]}, submit=True)
        self.assertTrue(saved["committed"])
        first, second = [MetricCapture.objects.get(pk=row["id"]) for row in saved["rows"]]
        self.assertEqual((first.gmv, second.gmv, second.ad_spend), (Decimal(0), None, Decimal(0)))
        self.assertNotIn("原备注", first.raw_payload)

    def test_new_imports_require_current_facts_but_exact_historical_rows_can_replay(self):
        raw_room = self.row("room-existing")
        raw_person = self.row("person-existing", live_participant_id=self.participant.pk,
                              coverage_start_at=(self.start + timedelta(hours=1)).replace(tzinfo=None).isoformat())
        original = self.commit(raw_room, raw_person)
        self.assertTrue(original["committed"], original)
        original_ids = [item["id"] for item in original["rows"]]
        participant = LiveParticipant.objects.create(
            session=self.session, employee_id=self.participant.employee_id, member_id=self.participant.member_id,
            role_code=self.participant.role_code, joined_at=self.participant.joined_at, left_at=self.participant.left_at,
            duration_seconds=self.participant.duration_seconds, participant_key=self.participant.participant_key,
            revision_no=2, supersedes=self.participant, correction_reason="确认参与段更正", performance_share="0.9",
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        new_person = raw_person | {"source_record_key": "person-new"}
        new_room = self.row("room-new")
        after_person = self.preflight(new_person, new_room)
        self.assertEqual([row["outcome"] for row in after_person["rows"]], ["ERROR", "NEW"])
        self.assertEqual(after_person["rows"][0]["errors"][0]["field"], "live_participant_id")
        self.assertTrue(self.commit(new_person | {"live_participant_id": participant.pk})["committed"])

        session = LiveSession.objects.create(
            project_room=self.room, project_version_id=self.session.project_version_id, session_key=self.session.session_key,
            actual_start_at=self.session.actual_start_at, actual_end_at=self.session.actual_end_at,
            duration_seconds=self.session.duration_seconds, business_date=self.session.business_date,
            revision_no=2, supersedes=self.session, correction_reason="确认场次更正",
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        historical = self.commit(raw_room, raw_person)
        self.assertTrue(historical["committed"])
        self.assertEqual(historical["new_count"], 0)
        self.assertEqual([item["id"] for item in historical["rows"]], original_ids)
        blocked = self.commit(new_room, self.row("replacement-room", session_id=session.pk))
        self.assertFalse(blocked["committed"])
        self.assertEqual(blocked["rows"][0]["errors"][0]["field"], "session_id")
        self.assertFalse(MetricCapture.objects.filter(source_record_key="replacement-room").exists())
        self.assertTrue(self.commit(self.row("replacement-room", session_id=session.pk))["committed"])

    @staticmethod
    def original_document(*rows):
        content = io.StringIO(newline="")
        csv.writer(content).writerows([("来源标识", "金额", "金额", "与读数无关的备注"), *rows])
        return "\ufeff" + content.getvalue()

    @staticmethod
    def original_mapping(row):
        return {
            "source_record_key": {"column": 1}, "gmv": {"column": 2}, "gsv": {"column": 3},
            **{field: {"value": str(row[field])} for field in (
                "session_id", "reading_kind_code", "source_version_key", "captured_at", "coverage_start_at", "coverage_end_at",
            )},
        }

    def test_preflight_performs_no_writes_and_import_keeps_lineage_and_confirmation(self):
        raw = self.row()
        missing = self.row(
            "待核对样例", live_participant_id=self.participant.pk, reading_kind_code="UNRESOLVED",
            coverage_start_at="", coverage_end_at="", gmv="", gsv="",
        )
        with CaptureQueriesContext(connection) as captured:
            preview = self.preflight(raw, missing)
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in captured))
        self.assertEqual([(row["line"], row["status_code"]) for row in preview["rows"]], [(2, "DRAFT"), (3, "INCOMPLETE")])
        self.assertFalse(MetricCapture.objects.exists())

        result = self.commit(raw, missing)
        self.assertTrue(result["committed"])
        self.assertEqual(result["new_count"], 2)
        capture = MetricCapture.objects.get(pk=result["rows"][0]["id"])
        self.assertEqual(capture.project_room, self.room)
        self.assertEqual(capture.gsv, Decimal("123.456789"))
        self.assertEqual(capture.gmv, Decimal(0))
        self.assertEqual(capture.source_system_code, "STANDARD_CSV")
        self.assertEqual(capture.raw_payload["source_record_key"], "源记录, 甲")
        pending = MetricCapture.objects.get(pk=result["rows"][1]["id"])
        self.assertEqual(pending.live_participant, self.participant)
        self.assertIsNone(pending.gsv)

        confirm_metric_capture(capture.pk)
        interval = confirm_session_metric(record_session_metric(
            session_id=self.session.pk, interval_start_at=self.start, interval_end_at=self.end, end_capture_id=capture.pk,
        ).pk)
        self.assertEqual(interval.gsv, capture.gsv)
        retry = self.commit(missing, raw)
        self.assertEqual(retry["new_count"], 0)
        self.assertEqual(retry["rows"][1]["id"], capture.pk)
        self.assertEqual(retry["rows"][1]["status_code"], "CONFIRMED")

    def test_mixed_file_revalidates_all_rows_and_never_partially_imports(self):
        rows = (
            self.row(), self.row("其他品牌", session_id=self.other_session.pk), self.row("参与范围", live_participant_id=self.participant.pk),
            self.row("精度过长", gsv="1.0000001"), self.row("未选累计序列", reading_kind_code="CUMULATIVE"),
            self.row("源记录, 甲", source_version_key="2"),
        )
        preview = self.preflight(*rows)
        commit = self.commit(*rows)
        self.assertFalse(commit["committed"])
        self.assertEqual(preview["rows"], commit["rows"])
        self.assertEqual([row["line"] for row in commit["rows"] if row["errors"]], [3, 4, 5, 6, 7])
        self.assertFalse(MetricCapture.objects.exists())

    def test_rechecks_existing_version_and_rolls_back_late_failure(self):
        first = self.row("第一条")
        competing = self.row("同一来源")
        self.assertEqual(self.preflight(first, competing)["rows"][1]["outcome"], "NEW")
        self.assertTrue(self.commit(self.row("同一来源", gsv="9"))["committed"])
        blocked = self.commit(first, competing)
        self.assertFalse(blocked["committed"])
        self.assertIn("同一来源版本", blocked["rows"][1]["errors"][0]["message"])
        self.assertFalse(MetricCapture.objects.filter(source_record_key="第一条").exists())

        def competing_write(**kwargs):
            if kwargs["source_record_key"] == "同时写入" and not kwargs.get("validate_only"):
                raise IntegrityError("重复来源")
            return record_metric_capture(**kwargs)

        with patch("apps.pm.services.metric_capture_import.record_metric_capture", side_effect=competing_write):
            blocked = self.commit(first, self.row("同时写入"))
        self.assertFalse(blocked["committed"])
        self.assertEqual(MetricCapture.objects.count(), 1)

    def test_cumulative_can_share_a_counter_start_before_the_session(self):
        start = "2026-11-03T20:00"
        baseline = self.row(
            "累计基线", reading_kind_code="CUMULATIVE", series_key="同一序列", coverage_start_at=start,
            coverage_end_at="2026-11-03T22:00", captured_at="2026-11-03T22:00", gmv="5", gsv="",
        )
        final = self.row(
            "累计结束", reading_kind_code="CUMULATIVE", series_key="同一序列", coverage_start_at=start, gmv="15", gsv="",
        )
        result = self.commit(baseline, final)
        self.assertTrue(result["committed"])
        base_id, end_id = [row["id"] for row in result["rows"]]
        confirm_metric_capture(base_id)
        confirm_metric_capture(end_id)
        interval = record_session_metric(
            session_id=self.session.pk, interval_start_at=self.start, interval_end_at=self.end,
            baseline_capture_id=base_id, end_capture_id=end_id,
        )
        self.assertEqual(interval.gmv, Decimal(10))

    def test_invalid_header_or_quoted_row_remains_read_only(self):
        invalid = "session,source\n1,unknown"
        result = commit_capture_import(project_id=self.project.pk, content=invalid)
        self.assertIn("表头", result["errors"][0])
        content = self.document(self.row()) + '"missing end quote'
        result = commit_capture_import(project_id=self.project.pk, content=content)
        self.assertIn("第 3 行", result["errors"][0])
        self.assertFalse(MetricCapture.objects.exists())

    def test_mapped_preflight_is_read_only_and_uses_standard_source_identity(self):
        first, second = self.row(), self.row("其他标识")
        source = self.original_document(
            (first["source_record_key"], first["gmv"], first["gsv"], "与读数无关的数据"),
            (second["source_record_key"], second["gmv"], second["gsv"], "仅供原表核对"),
        )
        request = {"project_id": self.project.pk, "content": source, "column_mapping": self.original_mapping(first)}
        original = self.commit(first)["rows"][0]["id"]
        with CaptureQueriesContext(connection) as captured:
            columns = capture_import_columns(source)["columns"]
            preview = preflight_capture_import(**request)
        self.assertEqual(columns[1:3], [{"index": 2, "label": "金额"}, {"index": 3, "label": "金额"}])
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in captured))
        self.assertEqual([(row["line"], row["outcome"]) for row in preview["rows"]], [(2, "EXISTING"), (3, "NEW")])
        self.assertEqual(preview["rows"][1]["mapped_values"], {"gmv": "0", "gsv": "123.456789", "ad_spend": None})
        self.assertEqual(MetricCapture.objects.count(), 1)

        result = commit_capture_import(**request, preview_token=preview["preview_token"])
        self.assertTrue(result["committed"])
        self.assertEqual(result["new_count"], 1)
        self.assertEqual(result["rows"][0]["id"], original)
        self.assertEqual(result["rows"][1]["mapped_values"], preview["rows"][1]["mapped_values"])
        added = MetricCapture.objects.get(pk=result["rows"][1]["id"])
        self.assertEqual(added.source_line_key, "ROOT")
        self.assertEqual(added.raw_payload, {field: str(value) for field, value in second.items()})
        self.assertEqual(added.gsv, Decimal("123.456789"))
        self.assertNotIn("仅供原表核对", json.dumps(added.raw_payload, ensure_ascii=False))
        legacy_retry = self.commit(second)
        self.assertEqual((legacy_retry["new_count"], legacy_retry["rows"][0]["id"]), (0, added.pk))
        self.assertNotIn("preview_token", legacy_retry)
        self.assertNotIn("mapped_values", legacy_retry["rows"][0])

    def test_mapped_wrong_width_reports_original_physical_line_and_cannot_write(self):
        row = self.row()
        source = self.original_document(("首条", "0", "9", "原表\n两行备注"), ("宽度不符", "0", "9"), ("末条", "2", "9", ""))
        request = {"project_id": self.project.pk, "content": source, "column_mapping": self.original_mapping(row)}
        preview = preflight_capture_import(**request)
        self.assertEqual([entry["line"] for entry in preview["rows"]], [2, 4, 5])
        self.assertIn("列数", preview["rows"][1]["errors"][0]["message"])
        self.assertIsNone(preview["preview_token"])
        self.assertFalse(commit_capture_import(**request, preview_token="非法摘要")["committed"])
        quoted = preflight_capture_import(**(request | {"content": source + '"未闭合'}))
        self.assertIn("第 6 行", quoted["errors"][0])
        self.assertFalse(MetricCapture.objects.exists())

    def test_mapped_preview_token_binds_original_file_columns_and_project(self):
        row = self.row()
        mapping = self.original_mapping(row)
        source = self.original_document(("一次登记", "0", "9", "无关备注"))
        request = {"project_id": self.project.pk, "content": source, "column_mapping": mapping}
        token = preflight_capture_import(**request)["preview_token"]
        self.assertIsInstance(token, str)
        for changes in ({"preview_token": None}, {"content": source.replace("无关备注", "无关改字")},
                        {"column_mapping": mapping | {"gmv": {"column": 3}}}, {"project_id": self.other_project.pk}):
            with self.subTest(changes=tuple(changes)):
                result = commit_capture_import(**(request | {"preview_token": token} | changes))
                self.assertFalse(result["committed"])
                self.assertIsNone(result["preview_token"])
                self.assertIn("重新预检", result["errors"][0])
        self.assertFalse(MetricCapture.objects.exists())

        reordered = dict(reversed(list(mapping.items())))
        accepted = commit_capture_import(**(request | {"column_mapping": reordered}), preview_token=token)
        self.assertEqual(accepted["new_count"], 1)

    def test_mapping_rejects_fixed_amounts_and_revalidates_after_preview(self):
        row = self.row()
        source = self.original_document(("先出现", "0", "2", ""), ("已被更正", "0", "9", ""))
        mapping = self.original_mapping(row)
        request = {"project_id": self.project.pk, "content": source, "column_mapping": mapping}
        for wrong in (mapping | {"gsv": {"value": "0"}}, mapping | {"source_line_key": {"value": "ROOT"}},
                      {field: binding for field, binding in mapping.items() if field != "session_id"}):
            rejected = preflight_capture_import(**(request | {"column_mapping": wrong}))
            self.assertTrue(rejected["errors"])
            self.assertIsNone(rejected["preview_token"])
        token = preflight_capture_import(**request)["preview_token"]
        self.assertTrue(self.commit(self.row("已被更正", gsv="8"))["committed"])
        blocked = commit_capture_import(**request, preview_token=token)
        self.assertFalse(blocked["committed"])
        self.assertIn("同一来源版本", blocked["rows"][1]["errors"][0]["message"])
        self.assertFalse(MetricCapture.objects.filter(source_record_key="先出现").exists())

    def test_preview_routes_support_mapping_without_changing_the_legacy_request(self):
        factory = RequestFactory()
        row = self.row()
        source = self.original_document((row["source_record_key"], row["gmv"], row["gsv"], ""))

        def post(view, payload):
            request = factory.post("/preview", payload, content_type="application/json")
            return json.loads(view.__wrapped__(request).content)

        self.assertEqual(post(import_views.columns, {"csv": source})["columns"][0], {"index": 1, "label": "来源标识"})
        payload = {"project_id": self.project.pk, "csv": source, "column_mapping": self.original_mapping(row)}
        mapped = post(import_views.preflight, payload)
        self.assertFalse(post(import_views.commit, payload)["committed"])
        self.assertTrue(post(import_views.commit, payload | {"preview_token": mapped["preview_token"]})["committed"])
        legacy = post(import_views.preflight, {"project_id": self.project.pk, "csv": self.document(row)})
        self.assertEqual(legacy["rows"][0]["outcome"], "EXISTING")
        self.assertNotIn("preview_token", legacy)

    def test_mapped_timestamp_accepts_space_and_retains_source_value(self):
        row = self.row("空格分隔时间")
        times = {field: row[field].replace("T", " ") for field in ("captured_at", "coverage_start_at", "coverage_end_at")}
        source = self.original_document((row["source_record_key"], row["gmv"], row["gsv"], ""))
        request = {"project_id": self.project.pk, "content": source, "column_mapping": self.original_mapping(row | times)}
        legacy = self.preflight(row | times)
        self.assertEqual(legacy["rows"][0]["outcome"], "ERROR")
        preview = preflight_capture_import(**request)
        self.assertEqual(preview["rows"][0]["outcome"], "NEW")
        result = commit_capture_import(**request, preview_token=preview["preview_token"])
        record = MetricCapture.objects.get(pk=result["rows"][0]["id"])
        self.assertEqual(record.captured_at, self.end)
        self.assertEqual({key: record.raw_payload[key] for key in times}, times)

    def test_workbook_preview_binds_file_and_sheet_and_preserves_source_identity(self):
        source = self.row("工作簿来源")
        workbook = Workbook()
        workbook.active.title = "经营"
        for sheet in (workbook.active, workbook.create_sheet("同值备份")):
            sheet.append(["标题"])
            sheet.append([])
            sheet.append(["来源标识", "金额", "金额", "备注"])
            sheet.append([source["source_record_key"], 0, 123.456789, "=1+1"])

        def encoded():
            with io.BytesIO() as stream:
                workbook.save(stream)
                return b64encode(stream.getvalue()).decode("ascii")

        file = {"data": encoded(), "sheet": "经营", "header_row": 3}
        inputs = {"project_id": self.project.pk, "workbook": file, "column_mapping": self.original_mapping(source)}
        preview = preflight_capture_import(**inputs)
        self.assertEqual(preview["rows"][0]["line"], 4)
        self.assertEqual(preview["rows"][0]["mapped_values"], {"gmv": "0", "gsv": "123.456789", "ad_spend": None})
        token = preview["preview_token"]
        self.assertIsNotNone(token)
        for change in ({"sheet": "同值备份"}, {"header_row": 1}):
            report = commit_capture_import(**(inputs | {"workbook": file | change}), preview_token=token)
            self.assertFalse(report["committed"])
        workbook["同值备份"]["D4"] = "未选工作表改字"
        changed = commit_capture_import(**(inputs | {"workbook": file | {"data": encoded()}}), preview_token=token)
        self.assertIn("重新预检", changed["errors"][0])
        self.assertFalse(MetricCapture.objects.exists())
        self.assertTrue(commit_capture_import(**inputs, preview_token=token)["committed"])
        self.assertEqual(MetricCapture.objects.get().gsv, Decimal("123.456789"))
        self.assertEqual(self.commit(source)["new_count"], 0)
        workbook.close()
