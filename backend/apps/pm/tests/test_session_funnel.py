"""正式场次原表核对原值、版本、来源隔离及动作与字段权限。"""
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.tests import test_performance_inputs as samples
from apps.org.models import Department
from apps.pm.models import MetricCapture, Project
from apps.pm.services.funnel_sources import record_funnel_source
from apps.pm.services.operations import confirm_live_session, record_live_session, revise_live_session
from apps.rbac.services.registry import get_catalog
from .test_self_gsv import png


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class SessionFunnelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        samples.PerformanceInputTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_superuser("funnel_admin", PASSWORD, must_change_password=False)
        call_command("publish_workbench", apply=True, enable=True, verbosity=0)
        dept = cls.session.project_version.department
        other = Department.objects.create(code="FUN-OUT", name="另一部门")
        for name, department, rights, fields in (
            ("funnel_reader", dept, "view", None),
            ("funnel_writer", dept, "view register_funnel", None),
            ("funnel_hidden", dept, "view register_funnel confirm_funnel", {"pm.live_session":{"status_code"}}),
            ("funnel_outside", other, "view register_funnel confirm_funnel", None),
        ):
            create_operator(admin=cls.admin, catalog=get_catalog(), username=name, password=PASSWORD,
                            department=department, department_ids=(department.pk,), rights={"pm.live_session":rights},
                            menus=("pm.live_session",), read_fields=fields)

    def setUp(self):
        sign_in(self.client, self.admin.username)
        self.base = f"/api/pm/live-sessions/{self.session.pk}/"
        self.sources = self.base + "funnel-sources/"
        self.catalog = self.base + "funnel-definitions/"
        self.raw = {"source_record_key":"报表1", "source_version_key":"源1", "source_reference":"原表第1页",
                    "captured_at":self.end.isoformat(), "fields":[{"raw_label":"互动率","raw_value":" 05.0% ","raw_unit":"%"}]}
        self.definition = {"metric_code":"test_peak", "name":"最高在线", "unit_code":"人", "value_kind_code":"INTEGER",
                           "definition_version":"V1", "definition_text":"来源表报告的单场最高在线人数"}

    def post(self, url, payload, expected):
        response = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def test_raw_mapping_correction_confirmation_and_history(self):
        original = self.post(self.sources, self.raw, 201)
        self.assertEqual(self.post(self.sources, self.raw, 201)["id"], original["id"])
        self.assertEqual(original["status_code"], "INCOMPLETE")
        self.post(f"{self.sources}{original['id']}/confirm/", {}, 400)
        definition = self.post(self.catalog, self.definition, 201)
        mapped = {"raw_label":"最高在线", "raw_value":"000", "raw_unit":"人", "metric_definition_id":definition["id"], "value":"0"}
        changed = self.raw | {"supersedes_id":original["id"], "source_version_key":"源2", "correction_reason":"补录在线人数",
                              "fields":[mapped, *self.raw["fields"], {"raw_label":"UV价值","raw_value":"","raw_unit":"元"}]}
        row = self.post(self.sources, changed, 201)
        self.assertEqual(row["status_code"], "DRAFT")
        confirmed = self.post(f"{self.sources}{row['id']}/confirm/", {}, 200)
        self.assertEqual(confirmed["fields"][0]["value"], "0")
        self.assertTrue(confirmed["is_current"])
        self.assertEqual([f["raw_value"] for f in confirmed["fields"]], ["000", " 05.0% ", ""])
        self.assertEqual(self.post(self.sources, changed, 201)["id"], row["id"])
        self.post(self.sources, changed | {"source_reference":"内容冲突"}, 400)
        page = self.client.get(self.sources, {"page_size":1}).json()
        self.assertEqual(page["count"], 2)
        self.assertNotIn("fields", page["results"][0])
        self.assertFalse(self.client.get(self.sources, {"page_size":1,"page":2}).json()["results"][0]["can_correct"])
        self.assertEqual(self.client.get(f"{self.sources}{original['id']}/").json()["fields"][0]["raw_value"], " 05.0% ")
        self.assertFalse(MetricCapture.objects.filter(source_system_code="MANUAL_FUNNEL").exclude(session=self.session).exists())
        self.assertEqual(self.client.post(f"/api/pm/readings/{row['id']}/confirm/", {}, content_type="application/json").status_code, 403)

    def test_reference_labels_units_and_explicit_standard_values(self):
        """原图各项按原表存储，标准单位以所选定义为准，不推算缺项。"""
        labels = [("五维四率", None, None), ("GPM", "007.20", "元"), ("UV价值", "0.80", "元"),
                  ("涨粉率", "0%", "%"), ("互动率", "7.50%", "%"), ("粉丝成交占比", "12%", "%"),
                  ("退款率", "3%", "%"), ("客单价", "50", "元"), ("平均观看时长", "1.25", "分钟"),
                  ("最高在线", "0050", "人"), ("平均在线", "30", "人")]
        fields = [dict(raw_label=label, raw_value=value, raw_unit=unit) for label, value, unit in labels]
        for index, code, unit, value in ((1, "gpm", "元", "7.20"), (4, "interact", "比例", "0.075"),
                                         (8, "view_seconds", "秒", "75"), (9, "peak_viewers", "人", "50")):
            definition = self.post(self.catalog, self.definition | {"metric_code": code, "name": labels[index][0],
                "unit_code": unit, "value_kind_code": "DECIMAL", "definition_text": "按原表说明核对标准值和单位"}, 201)
            fields[index].update(metric_definition_id=definition["id"], value=value)
        row = self.post(self.sources, self.raw | {"fields": fields}, 201)
        details = self.post(f"{self.sources}{row['id']}/confirm/", {}, 200)["fields"]
        self.assertEqual([(f["raw_label"], f["raw_value"], f["raw_unit"]) for f in details], labels)
        self.assertEqual(details[4]["value"], "0.075000")
        self.assertEqual(details[8]["metric_definition"]["unit_code"], "秒")
        self.assertEqual(details[8]["value"], "75.000000")
        self.assertEqual(details[0]["mapping_status"], "UNMAPPED")

    def test_same_number_on_two_sessions_and_wrong_parent(self):
        other = confirm_live_session(record_live_session(project_room_id=self.room.pk, session_key="另外一场",
            business_date=(self.start+timedelta(days=1)).date(), actual_start_at=self.start+timedelta(days=1),
            actual_end_at=self.end+timedelta(days=1)).pk)
        second = f"/api/pm/live-sessions/{other.pk}/funnel-sources/"
        first = self.post(self.sources, self.raw, 201)
        saved = self.post(second, self.raw | {"captured_at":other.actual_end_at.isoformat()}, 201)
        self.assertNotEqual(first["id"], saved["id"])
        self.assertEqual(self.client.get(f"{second}{first['id']}/").status_code, 403)
        self.post(second, self.raw | {"supersedes_id":first["id"], "correction_reason":"误选前版","source_version_key":"源2"}, 403)
        self.post(self.sources, self.raw | {"confirm":True}, 400)

    def test_rights_on_source_definition_and_historical_department(self):
        definition = self.post(self.catalog, self.definition, 201)
        # 项目调动后，原场仍属于确认时的经营部门。
        Project.objects.filter(pk=self.room.project_id).update(department=Department.objects.get(code="FUN-OUT"))
        for name in ("funnel_hidden", "funnel_outside"):
            sign_in(self.client, name)
            self.assertEqual(self.client.get(self.sources).status_code, 403)
            self.post(self.sources, self.raw, 403)
            self.assertEqual(self.client.get(self.catalog).status_code, 403)
        sign_in(self.client, "funnel_writer")
        self.assertEqual(self.client.get(self.catalog).json()["results"], [])
        self.post(self.catalog, self.definition, 403)
        self.post(self.sources, self.raw | {"fields":[{"raw_label":"在线","metric_definition_id":definition["id"],"value":"3"}]}, 403)
        row = self.post(self.sources, self.raw, 201)
        self.post(f"{self.sources}{row['id']}/confirm/", {}, 403)
        sign_in(self.client, "funnel_reader")
        self.assertFalse(self.client.get(self.sources).json()["can_register"])
        self.post(self.sources, self.raw, 403)
        self.assertFalse(self.client.get(f"{self.sources}{row['id']}/").json()["can_correct"])

    def test_legacy_source_keeps_line_identity_and_its_adopted_definition(self):
        """历史来源使用 ROOT 行键，既有采用口径可随原单保留。"""
        definition_id = self.post(self.catalog, self.definition, 201)["id"]
        fields = [{"raw_label":"人数", "raw_value":"001", "raw_unit":"人", "metric_definition_id":definition_id, "value":"1"}]
        prior = record_funnel_source(project_id=self.room.project_id, session_id=self.session.pk, scope_code="SESSION",
            source_record_key="早期来源", source_version_key="源1", source_reference="原表", fields=fields, captured_at=self.end)
        self.assertEqual(prior.source_line_key, "ROOT")
        sign_in(self.client, "funnel_writer")
        self.assertEqual(self.client.get(self.catalog).json()["results"], [])
        payload = self.raw | {"source_record_key":"早期来源", "source_version_key":"源2", "supersedes_id":prior.pk,
                              "correction_reason":"原表重发", "fields":[fields[0] | {"raw_value":"002", "value":"2"}]}
        row = self.post(self.sources, payload, 201)
        self.assertEqual(self.post(self.sources, payload, 201)["id"], row["id"])
        self.assertEqual(MetricCapture.objects.get(pk=row["id"]).source_line_key, "ROOT")
        self.assertEqual(row["fields"][0]["value"], "2")

    def test_replaced_session_remains_readable_without_writes(self):
        row = self.post(self.sources, self.raw, 201)
        replaced = revise_live_session(self.session.pk, business_date=self.start.date(), actual_start_at=self.start,
                                       actual_end_at=self.end+timedelta(minutes=1), correction_reason="核对下播时间")
        confirm_live_session(replaced.pk)
        page = self.client.get(self.sources).json()
        self.assertFalse(page["can_register"])
        self.assertFalse(page["results"][0]["can_correct"])
        self.post(self.sources, self.raw | {"source_record_key":"再登记"}, 400)
        self.post(f"{self.sources}{row['id']}/confirm/", {}, 400)
        self.assertEqual(self.client.get(f"/api/pm/live-sessions/{replaced.pk}/funnel-sources/").json()["count"], 0)

    def test_uv_templates_from_confirmed_sources_and_conflict(self):
        catalog=self.client.get(self.catalog,{"page_size":100}).json()
        named={d["metric_code"]:d for d in catalog["results"]}
        def fields(template, counts):
            return [{"raw_label":s["label"],"raw_value":str(v),"raw_unit":"人","value":str(v),
                     "metric_definition_id":named[s["code"]]["id"]} for s,v in zip(template["stages"],counts)]
        month=self.session.business_date.strftime("%Y-%m")
        report=self.base+"funnel-report/"
        for template in catalog["funnel_templates"]:
            query={"month":month,"template":template["key"]}
            payload={**self.raw,"source_record_key":template["key"],"funnel_template":template["key"],
                     "fields":fields(template,[1000,500,250,100,0])}
            bad=[*payload["fields"]];bad[0]={**bad[0],"raw_unit":"次"}
            self.post(self.sources,payload|{"fields":bad},400)
            saved=self.post(self.sources,payload,201)
            self.assertEqual(self.client.get(report,query).json()["counts"],[None]*5)
            self.post(self.sources+str(saved["id"])+"/confirm/",{},200)
            result=self.client.get(report,query).json()
            self.assertEqual(result["rates"],["50.00","50.00","40.00","0.00"])
            self.assertEqual(result["results"][0]["sources"],[saved["id"]])
            other=self.post(self.sources,payload|{"source_record_key":template["key"]+"-extra"},201)
            self.post(self.sources+str(other["id"])+"/confirm/",{},200)
            self.assertEqual(self.client.get(report,query).json()["results"][0]["state"],"CONFLICT")
        sign_in(self.client,"funnel_outside")
        self.assertEqual(self.client.get(report,query).status_code,403)

    @patch("apps.pm.capture_preview_api.recognize_lines", return_value=[])
    def test_screenshot_permissions_and_preview_only(self, recognize):
        actions = ["interval-screenshot/", "funnel-screenshot/"]
        def preview(action):
            image = SimpleUploadedFile("验收.png", png(), content_type="image/png")
            return self.client.post(self.base+action, {"screenshot":image})
        before = MetricCapture.objects.count()
        for action in actions:
            self.assertEqual(preview(action).status_code,200)
        self.assertEqual(recognize.call_count,2)
        self.assertEqual(MetricCapture.objects.count(),before)
        for username in ("funnel_reader","funnel_hidden","funnel_outside"):
            sign_in(self.client,username)
            for action in actions:
                self.assertEqual(preview(action).status_code,403)
        self.assertEqual(recognize.call_count,2)
