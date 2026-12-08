"""外部榜单按项目权限整表确认，覆盖文件重送、更正竞争、源系统和原件权限。"""

from datetime import date
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from openpyxl import Workbook

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.models import Employee
from apps.infra.models import Dictionary, DictionaryItem
from apps.org.models import Department
from apps.rbac.services.authorization import (
    FieldRule,
    GrantRule,
    assign_role,
    create_role,
    replace_authorizations,
)
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from ..external_rank_declaration import LABELS, RESOURCE, WRITE
from ..external_rank_models import ExternalHostRank
from ..models import Project, ProjectMember
from ..services.projects import create_client


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ExternalHostRankTests(TestCase):
    base = "/api/pm/host-external-ranks/"
    query = {"start": "2022-05-01", "end": "2022-05-31"}

    @classmethod
    def setUpTestData(cls):
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.admin = User.objects.create_superuser("external_root", PASSWORD, must_change_password=False)
        cls.user = User.objects.create_user("external_op", PASSWORD, must_change_password=False)
        cls.role = create_role(
            actor=cls.admin, catalog=catalog, code="test_external_op", name="项目运营", protected=True
        )
        assign_role(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, user_id=cls.user.pk)
        cls.department = Department.objects.create(code="rank_dept", name="模拟项目部")
        other = Department.objects.create(code="rank_other", name="其他项目部")
        customer = create_client(request_key="test-rank", name="模拟客户")
        first = date(2022, 5, 1)
        for n, dep in enumerate((cls.department, other), 1):
            project = Project.objects.create(
                client=customer,
                project_code=f"E{n}",
                code_month=first,
                sequence_no=n,
                create_request_key=f"external-{n}",
                create_request_fingerprint="d" * 64,
                name=f"测试品牌{n}",
                department=dep,
                starts_on=first,
            )
            if n == 1:
                cls.project = project
            else:
                cls.other = project
        cls.people = [Employee.objects.create(full_name=f"测试主播{i}") for i in range(3)]
        for i, person in enumerate(cls.people):
            ProjectMember.objects.create(
                project=cls.project,
                employee=person,
                role_code="HOST",
                role_name_snapshot="主播",
                valid_from=date(2022, 4, 1),
                valid_to=first if i == 2 else None,
                status_code="CONFIRMED",
                confirmed_at=timezone.now(),
            )
        cls.source = DictionaryItem.objects.create(
            dictionary=Dictionary.objects.get(code="host_rank_source"), code="demo", name="模拟来源"
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.user.username).status_code, 200)
        self.grant()

    def grant(self, download=True):
        grants = []
        for resource, action, fields in (
            ("pm.project", "view", ("name",)),
            ("pm.member", "view", ("project_id", "employee_id", "role_code", "valid_from", "valid_to")),
            (RESOURCE, "view", set(LABELS) - {"id", "content"}),
            (RESOURCE, "create", WRITE),
            (
                RESOURCE,
                "download",
                ("filename", "rankings", "content") if download else ("filename", "rankings"),
            ),
        ):
            grants.append(
                GrantRule(
                    resource + ".action." + action,
                    "CUSTOM",
                    (self.department.pk,),
                    tuple(
                        FieldRule(
                            resource + ".field." + key,
                            "HIDDEN" if action == "create" else "PLAIN",
                            can_write=action == "create",
                        )
                        for key in fields
                    ),
                )
            )
        replace_authorizations(
            actor=self.admin,
            catalog=get_catalog(),
            role_id=self.role.pk,
            menus=(RESOURCE + ".menu.manage", "pm.project.menu.manage", "pm.member.menu.manage"),
            grants=tuple(grants),
        )

    def csv(self, ranks=(4, 4)):
        body = "员工编号,外部名次,指标值\n"
        return (body + "".join(f"{p.pk},{rank},1.00\n" for p, rank in zip(self.people, ranks))).encode(
            "utf-8-sig"
        )

    def upload(self, step, raw=None, name="模拟榜单.csv", **extra):
        form = {
            "project_id": self.project.pk,
            "period_start": self.query["start"],
            "period_end": self.query["end"],
            "metric": "模拟指标",
            "source_code": "demo",
            "file": SimpleUploadedFile(name, raw or self.csv()),
            **extra,
        }
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return self.client.post(self.base + step + "/", form, HTTP_X_CSRFTOKEN=token)

    def preview(self, **kwargs):
        response = self.upload("preview", **kwargs)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def confirm(self, preview, **kwargs):
        response = self.upload("confirm", token=preview["token"], **kwargs)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_preview_duplicate_correction_ties_dates_and_download_original(self):
        draft = self.preview()
        self.assertEqual([r["rank"] for r in draft["rows"]], [4, 4])
        self.assertFalse(ExternalHostRank.objects.exists())
        first = self.confirm(draft)
        replay = self.confirm(draft)
        self.assertEqual(first["id"], replay["id"])
        self.assertFalse(replay["created"])
        workbook = Workbook()
        workbook.active.append(["员工编号", "外部名次"])
        workbook.active.append([self.people[0].pk, 7])
        buffer = BytesIO()
        workbook.save(buffer)
        new = {"name": "测试更正.xlsx", "raw": buffer.getvalue(), "reason": "模拟来源修正"}
        draft2 = self.preview(**new)
        self.assertIsNone(draft2["rows"][0]["value"])
        second = self.confirm(draft2, **new)
        self.assertEqual(second["revision"], 2)
        self.assertEqual(self.client.get(self.base, self.query).json()["count"], 1)
        self.assertEqual(self.client.get(self.base, {**self.query, "history": "1"}).json()["count"], 2)
        self.assertEqual(self.client.get(self.base, {**self.query, "end": "2022-05-30"}).json()["count"], 0)
        for obj, raw in ((first, self.csv()), (second, new["raw"])):
            self.assertEqual(self.client.get(f"{self.base}{obj['id']}/file/").content, raw)
        self.grant(download=False)
        self.assertFalse(self.client.get(self.base, self.query).json()["results"][0]["can_download"])
        self.assertEqual(self.client.get(f"{self.base}{first['id']}/file/").status_code, 403)

    def test_scope_source_members_and_stale_confirmation(self):
        opts = self.client.get(self.base + "options/", {"project_id": self.project.pk, **self.query})
        self.assertEqual(opts.status_code, 200, opts.content)
        self.assertEqual(set(opts.json()["employee_ids"]), {p.pk for p in self.people[:2]})
        self.assertEqual(self.upload("preview", project_id=self.other.pk).status_code, 403)
        self.assertEqual(self.upload("preview", source_code="unregistered").status_code, 400)
        self.assertEqual(self.upload("preview", raw=self.csv((4, 4, 2))).status_code, 400)
        draft = self.preview()
        self.assertEqual(self.upload("confirm", token=draft["token"], raw=self.csv((4, 2))).status_code, 400)
        self.confirm(draft)
        stale = {"raw": self.csv((2, 3)), "reason": "第一次预检"}
        change = {"raw": self.csv((2, 1)), "reason": "另外一次更正"}
        d1 = self.preview(**stale)
        self.confirm(self.preview(**change), **change)
        self.assertEqual(self.upload("confirm", token=d1["token"], **stale).status_code, 400)
        self.assertEqual(self.upload("preview", raw=self.csv((1, 2))).status_code, 400)
        self.assertEqual(ExternalHostRank.objects.count(), 2)
        DictionaryItem.objects.filter(pk=self.source.pk).update(is_active=False)
        self.assertEqual(self.upload("preview", **change).status_code, 400)
        row = ExternalHostRank.objects.get(revision_no=2)
        detail = self.client.get(f"{self.base}{row.pk}/")
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.json()["source_name"], "模拟来源")
        self.assertNotIn("employee_name", detail.json()["rankings"][0])
