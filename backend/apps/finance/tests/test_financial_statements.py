"""普通财务实办草稿、发布、换版、撤销及下载；每个用例使用独立私有文件根。"""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from openpyxl import Workbook

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog, Dictionary, DictionaryItem
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from ..services.financial_statements import SUBJECT_DICTIONARY
from ..statement_declaration import FIELDS, RESOURCE, WRITE
from ..statement_models import FinancialStatement


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class FinancialStatementTests(TestCase):
    url = "/api/finance/financial-statements/"

    @classmethod
    def setUpTestData(cls):
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.admin = User.objects.create_superuser("stmt_root", PASSWORD, must_change_password=False)
        cls.user = User.objects.create_user("stmt_operator", PASSWORD, must_change_password=False)
        cls.role = create_role(actor=cls.admin, catalog=catalog, code="stmt_op", name="财报验收", protected=True)
        assign_role(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, user_id=cls.user.pk)
        dictionary = Dictionary.objects.get(code=SUBJECT_DICTIONARY)
        DictionaryItem.objects.create(dictionary=dictionary, code="demo", name="验收公司")

    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.store = base/"private"
        self.enterContext(override_settings(MBOSS_RUNTIME_ROOT=base, MBOSS_PRIVATE_FILE_ROOT=self.store))
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.grant()

    def grant(self, content=True):
        grants = []
        for action, fields in (("view", set(FIELDS)-{"id","content"}), ("create", WRITE), ("publish", ()),
                               ("withdraw", ("withdraw_reason",)), ("download", ("content","filename") if content else ("filename",))):
            grants.append(GrantRule(RESOURCE+".action."+action, "ALL", (), tuple(
                FieldRule(RESOURCE+".field."+key, "HIDDEN" if action in ("create","withdraw") else "PLAIN",
                          can_write=action in ("create","withdraw")) for key in fields)))
        replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=self.role.pk,
                               menus=(RESOURCE+".menu.list",), grants=tuple(grants))

    def upload(self, *, filename="样表.pdf", raw=b"%PDF-1.7\nSample", key=None, **extra):
        body = {"subject_code":"demo","kind":"BALANCE","period_end":"2022-03-31","expected_revision":"0",
                "file": SimpleUploadedFile(filename,raw), **extra}
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return self.client.post(self.url, body, HTTP_X_CSRFTOKEN=token, HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def act(self, row, action, data=None):
        return submit(self.client, f"{self.url}{row.pk}/{action}/", data or {})

    def test_current_history_withdrawal_replay_and_byte_identity(self):
        key=uuid4()
        for _ in range(2):
            self.assertEqual(self.upload(key=key).status_code,204)
        self.assertEqual(self.upload(key=key, raw=b"%PDF-other").status_code,400)
        first=FinancialStatement.objects.get()
        self.assertEqual(self.act(first,"publish").status_code,204)
        self.assertEqual(self.upload(expected_revision="1",remark="补签",raw=b"%PDF-new").status_code,204)
        second=FinancialStatement.objects.get(revision_no=2)
        self.assertEqual(self.client.get(self.url).json()["count"],2)
        self.assertEqual(self.act(second,"publish").status_code,204)
        self.assertEqual(self.client.get(self.url).json()["count"],1)
        self.assertEqual(self.client.get(self.url,{"history":"1"}).json()["count"],2)
        for row,suffix in ((first,b"Sample"),(second,b"new")):
            response=self.client.get(f"{self.url}{row.pk}/file/")
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.content.endswith(suffix))
            self.assertIn("no-store",response["Cache-Control"])
        self.assertEqual(self.act(first,"withdraw",{"reason":"旧版停止分发"}).status_code,204)
        self.assertEqual(self.client.get(f"{self.url}{first.pk}/file/").status_code,403)
        self.assertEqual(self.client.get(f"{self.url}{second.pk}/file/").status_code,200)
        self.assertTrue(AuditLog.objects.filter(action="policy.read",resource_code=RESOURCE,target_id=str(second.pk)).exists())

    def test_profit_dates_filters_xlsx_and_permissions(self):
        output=BytesIO(); wb=Workbook(); wb.active["A1"]="利润表"; wb.save(output)
        self.assertEqual(self.upload(kind="PROFIT",period_start="2022-04-01").status_code,400)
        self.assertEqual(self.upload(subject_code="unset").status_code,400)
        self.assertEqual(self.upload(filename="假文件.xlsx").status_code,400)
        self.assertEqual(self.upload(kind="PROFIT",period_start="2022-01-01",filename="利润表.xlsx",raw=output.getvalue()).status_code,204)
        row=FinancialStatement.objects.get()
        self.assertEqual(self.client.get(self.url,{"subject":"demo","kind":"PROFIT","to_day":"2022-03-31"}).json()["count"],1)
        self.assertEqual(self.client.get(self.url,{"kind":"BALANCE"}).json()["count"],0)
        self.grant(content=False)
        self.assertNotIn("download",self.client.get(self.url).json()["results"][0]["actions"])
        self.assertEqual(self.client.get(f"{self.url}{row.pk}/file/").status_code,403)
        self.grant()
        self.assertEqual(self.client.get(f"{self.url}{row.pk}/file/").content,output.getvalue())

    def test_store_rollback_stale_version_and_no_unbound_file_access(self):
        with patch("apps.finance.services.financial_statements.record_change",side_effect=RuntimeError):
            self.assertEqual(self.upload().status_code,503)
        self.assertEqual(FinancialStatement.objects.count(),0)
        self.assertEqual(list(self.store.iterdir()),[])
        self.assertEqual(self.upload(expected_revision="2",remark="过期版本").status_code,400)
        self.assertEqual(self.upload().status_code,204)
        item=FinancialStatement.objects.get()
        self.assertEqual(self.upload().status_code,400)
        self.assertEqual(self.client.get("/api/infra/files/").status_code,403)
        DictionaryItem.objects.filter(code="demo").update(is_active=False)
        self.assertEqual(self.upload(kind="PROFIT",period_start="2022-01-01").status_code,400)
        self.assertEqual(self.client.get(f"{self.url}{item.pk}/file/").status_code,200)
