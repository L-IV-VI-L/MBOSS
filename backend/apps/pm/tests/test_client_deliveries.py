"""普通岗位分别验证对客白名单、跨版本回执、异议同事务、重试与撤权。"""
from datetime import timedelta
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.registry import get_catalog
from apps.pm.models import ClientDelivery, ClientReceipt, MonthResult, MonthlyTarget, ProjectException
from . import test_project_exceptions as exception_fixture


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ClientDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        exception_fixture.ProjectExceptionTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.get(username="ex_admin")
        # 独立交付动作可授予任一在职项目成员，不依赖项目负责人本身已有的月度目标与异常权限。
        cls.handler = cls.users["CONTROL"]
        catalog = get_catalog()
        cls.role = create_role(actor=cls.admin, catalog=catalog, code="report_operator", name="客户月报验收", protected=True)
        cls.dept = cls.project.department_id
        cls.month = (timezone.localdate().replace(day=1)-timedelta(days=1)).replace(day=1)
        cls.base = f"/api/pm/projects/{cls.project.pk}/client-deliveries/{cls.month:%Y-%m}/"
        cls.grants = []
        for resource, actions in {"pm.month_result":"view", "pm.monthly_target":"view", "pm.project_exception":"create",
                                  "pm.client_delivery":"view publish receipt download"}.items():
            for action in actions.split():
                fields = []
                for field in catalog.resources[resource].fields:
                    if not field.needs_permission:
                        continue
                    code = f"{resource}.field.{field.key}"
                    if action == "view" or action == "download" and field.key == "report":
                        fields.append(FieldRule(code, "PLAIN"))
                    elif action == "create" and field.writable or (action, field.key) in (("publish","report"), ("receipt","receipt")):
                        fields.append(FieldRule(code, can_write=True))
                cls.grants.append(GrantRule(f"{resource}.action.{action}", "CUSTOM", (cls.dept,), tuple(fields)))
        replace_authorizations(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, grants=tuple(cls.grants))
        assign_role(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, user_id=cls.handler.pk)
        cls.result = MonthResult.objects.create(project=cls.project, project_version=cls.project.versions.first(),
            period_month=cls.month, result_basis_code="CONFIRMED", income_basis_code="RECOGNIZED",
            selected_income_amount="6000.00", total_cost="1320.00", profit_amount="4680.00", labor_cost="1200.00",
            calculation_version="test", calculation_snapshot={}, confirmed_at=timezone.now(), status_code="CONFIRMED")
        MonthlyTarget.objects.create(project=cls.project, period_month=cls.month, revision_no=1, target_gsv="275000",
            status_code="CONFIRMED", confirmed_at=timezone.now(), submitted_on=cls.month, original_budget_payload={})

    def setUp(self):
        self.client = Client()
        self.assertEqual(sign_in(self.client, self.handler.username, PASSWORD).status_code, 200)

    def overview(self):
        response = self.client.get(self.base)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def payload(self, note):
        preview = self.overview()["preview"]
        return {"fields":["target_gsv"], "next_steps": note, "base_revision":preview["base_revision"], "basis":preview["basis"]}

    def post(self, suffix, data, key, expected=200):
        response = self.client.post(self.base+suffix, data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def test_versions_feedback_and_export(self):
        first = self.payload("复查品牌货盘")
        v1 = self.post("publish/", first, "v1")
        self.assertEqual(self.post("publish/", first, "v1"), v1)
        self.post("publish/", first, "stale", 400)
        r1 = f"{v1['id']}/receipts/"
        dispute = {"kind":"DISPUTE", "note":"客户邮件对结款提出异议"}
        self.assertEqual(self.post(r1, dispute, "dispute"), self.post(r1, dispute, "dispute"))
        self.assertEqual((ClientReceipt.objects.count(), ProjectException.objects.count()), (1,1))
        self.assertEqual(ProjectException.objects.get().month, self.month)
        self.assertEqual(ProjectException.objects.get().events.get().actor_member, self.members["CONTROL"])
        self.post(r1, {"kind":"ACK","note":"与之前回复不同"}, "dispute", 400)
        MonthResult.objects.create(project=self.project, project_version=self.result.project_version, period_month=self.month,
            revision_no=2, supersedes=self.result,result_basis_code="CONFIRMED",income_basis_code="RECOGNIZED", selected_income_amount="6200",
            total_cost="1320",profit_amount="4880",calculation_version="test",calculation_snapshot={},status_code="CONFIRMED",confirmed_at=timezone.now())
        second = self.payload("核对最新选品"); second["fields"] = []
        v2 = self.post("publish/", second, "v2")
        self.post(f"{v2['id']}/receipts/", {"kind":"ACK","note":"收到客户书面确认"}, "accepted")
        versions = self.overview()["versions"]
        self.assertEqual([r["revision"] for r in versions], [2,1])
        self.assertEqual([r["receipts"][0]["kind"] for r in versions], ["ACK","DISPUTE"])
        self.assertEqual(versions[1]["receipts"][0]["exception_status"], "OPEN")
        self.assertEqual(set(versions[1]["report"]), {"brand","month","settlement_amount","target_gsv","next_steps"})
        self.assertEqual(versions[0]["report"]["settlement_amount"], "6200.00")
        self.assertNotIn("target_gsv", versions[0]["report"])
        file = self.client.get(self.base+f"{v1['id']}/download/")
        self.assertEqual(file.status_code, 200, file.content)
        content = file.content.decode("utf-8-sig")
        self.assertIn("6000.00", content)
        for forbidden in ("1320", "4680", "工资", "利润", dispute["note"]):
            self.assertNotIn(forbidden, content)
        issue = ProjectException.objects.get()
        url = "/api/pm/project-exceptions/"
        self.assertEqual(self.client.get(url, {"project_id":self.project.pk,"month":f"{self.month:%Y-%m}","source_type":"RECEIPT",
            "source_id":issue.receipt_id}).json()["count"], 1)
        self.assertIn("客户月报 V1", self.client.get(url+f"{issue.pk}/").json()["source_label"])

    def test_revoke_source_and_deny_unagreed_fields(self):
        form = self.payload("下月工作")
        self.post("publish/", {**form,"fields":["labor_cost"]}, "bad", 400)
        self.post("publish/", {**form,"report":{"profit_amount":"10"}}, "extra", 400)
        self.assertFalse(ClientDelivery.objects.exists())
        report = self.post("publish/", form, "good")
        # 撤销指标来源权限，不会通过旧月报或下载间接读出该指标。
        replace_authorizations(actor=self.admin,catalog=get_catalog(),role_id=self.role.pk,
            grants=tuple(g for g in self.grants if not g.action.startswith("pm.monthly_target.")))
        self.assertEqual(self.overview()["versions"], [])
        self.assertEqual(self.client.get(self.base+f"{report['id']}/download/").status_code,403)
        self.post(f"{report['id']}/receipts/", {"kind":"ACK","note":"旧页"}, "stale-receipt",403)
