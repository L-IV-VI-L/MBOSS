"""用冻结经营月报核对成本、按项目拆分和归属权限；历史版本不读取新发生凭据。"""

from copy import deepcopy
from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.org.models import Department
from apps.hr.models import Employee
from apps.pm.models import Project
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.rbac.services.registry import get_catalog
from ..company_reports import SOURCE_FIELDS
from ..expense_mapping_declaration import RESOURCE as MAPPING
from ..services.company_reports import archive
from ..services.cost_analysis import BASE_FIELDS
from .company_month_data import expense, seed_company_month


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CostAnalysisTests(TestCase):
    month = date(2024, 5, 1)
    url = "/api/finance/analytics/costs/"
    rights = dict.fromkeys((*SOURCE_FIELDS, MAPPING, *BASE_FIELDS), "view")

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("cost_board_admin", PASSWORD, must_change_password=False)
        call_command("publish_workbench", apply=True, enable=True, verbosity=0)
        seed_company_month(cls.admin, get_catalog(), month=cls.month, with_user=False)
        cls.department = Department.objects.get(code="QA-MONTH")
        cls.other = Department.objects.create(code="C-OTHER", name="其他成本部门")
        cls.a, cls.b = Project.objects.order_by("pk")
        cls.first, _ = archive(cls.month)
        cls.operator("cost_global", company=True)

    @classmethod
    def operator(cls, name, *, company=False, hidden=None):
        return create_operator(
            admin=cls.admin,
            catalog=get_catalog(),
            username=name,
            password=PASSWORD,
            department=cls.department,
            department_ids=(cls.department.pk,),
            rights=cls.rights,
            menus=set(cls.rights),
            company_resources=set(cls.rights) if company else {MAPPING},
            read_fields=hidden,
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.login("cost_global")

    def login(self, name):
        self.assertEqual(sign_in(self.client, name, PASSWORD).status_code, 200)

    def get(self, *, sources=False, **values):
        return self.client.get(
            self.url + ("sources/" if sources else ""), {"start_month": "2024-05", **values}
        )

    def test_sheet_total_shared_once_paginated_and_origin(self):
        response = self.get(page_size=1)
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertTrue(data["company_visible"])
        self.assertEqual(data["count"], 2)
        self.assertEqual(len(data["results"]), 1)
        expected = {
            "labor": "21900.00",
            "direct": "23020.00",
            "shared": "12000.00",
            "company": "1350.00",
            "pending": "0.00",
            "pending_complete": True,
            "benchmark": "58270.00",
            "difference": "0.00",
            "total": "58270.00",
        }
        self.assertEqual(data["totals"], expected)
        self.assertEqual(self.get(page=2, page_size=1).json()["totals"], expected)
        snapshot = {i["code"]: i["amount"] for i in self.first.snapshot["items"] if Decimal(i["amount"])}
        self.assertEqual({i["code"]: i["amount"] for i in data["items"] if Decimal(i["amount"])}, snapshot)
        shares = self.get(sources=True, bucket="shared", item="RENT_UTILITIES_RENOVATION").json()
        self.assertEqual(shares["count"], 2)
        self.assertEqual({p["amount"] for p in shares["results"]}, {"8000.00", "4000.00"})
        self.assertEqual(len({p["source_id"] for p in shares["results"]}), 1)
        self.assertTrue(all(p["link"]["path"] == "/finance/manual-expenses" for p in shares["results"]))
        self.assertFalse(self.get(project_name=self.a.name).json()["company_visible"])
        self.assertEqual(self.get(department_id=self.department.pk).json()["totals"]["benchmark"], "56920.00")

    def test_version_pin_missing_month_and_pending_amount(self):
        expense(self.admin, "QA-MONTH", self.month, "OTHER", "7", suffix="PENDING")
        archive(self.month, actor=self.admin, expected=1, reason="新增待核凭据")
        report = self.get(end_month="2024-06").json()
        self.assertEqual(report["totals"]["pending"], "7.00")
        self.assertEqual(report["totals"]["total"], "58270.00")
        self.assertEqual([r["status"] for r in report["trend"]], ["PENDING", "MISSING"])
        self.assertIsNone(report["trend"][1]["total"])
        self.assertEqual(self.get(sources=True, bucket="pending").json()["count"], 1)
        old = self.get(sources=True, bucket="pending", end_month="2024-06", versions="2024-05:1,2024-06:0")
        self.assertEqual(old.json()["count"], 0)
        self.assertEqual(
            self.get(sources=True, month="2024-05", revision=1, bucket="pending").json()["count"], 0
        )
        self.assertEqual(self.get(sources=True, versions="2024-05:999").status_code, 400)
        self.assertEqual(self.get(sources=True, month="2024-06", revision=1).status_code, 400)
        self.assertEqual(self.get(end_month="2026-05").status_code, 400)

    def test_legacy_month_is_unchanged_and_matches_original(self):
        legacy = deepcopy(self.first.snapshot)
        del legacy["_pending_labor"]
        for p in legacy["projects"]:
            del p["department_id"]
        for e in legacy["expenses"]:
            for k in ("department_id", "source_revision", "bearer"):
                del e[k]
            for share in e["shares"]:
                del share["included"]
        self.first.snapshot = legacy
        self.first.source_digest = "a" * 64
        self.first.save(update_fields=("snapshot", "source_digest"))
        result = self.get().json()["totals"]
        self.assertEqual(
            (result["total"], result["shared"], result["difference"]), ("58270.00", "12000.00", "0.00")
        )
        same, created = archive(self.month, actor=self.admin, expected=1, reason="核对历史版本兼容")
        self.assertFalse(created)
        self.assertEqual(same.snapshot, legacy)

    def test_unallocated_labor_uses_frozen_batch_and_legacy_unknown_stays_unknown(self):
        from apps.pm.tests.test_month_results import MonthResultTests

        cost = MonthResultTests._employee_cost(self, Employee.objects.create(full_name="待核人工"), "35.00")
        batch = record_labor_allocation_batch(
            batch_code="unassigned-cost",
            period_month=self.month,
            coverage_code="COMPANY",
            rule_version="QA",
            sources=[
                {
                    "employee_month_cost_id": cost.pk,
                    "personnel_group_code": "CONTENT",
                    "basis_note": "等待核定去向",
                    "destinations": [],
                }
            ],
        )
        confirm_labor_allocation_batch(batch.pk)
        fiscal, _ = archive(self.month, actor=self.admin, expected=1, reason="回查余额")
        figures = self.get().json()["totals"]
        self.assertEqual(
            (figures["pending"], figures["pending_complete"], figures["total"]), ("35.00", True, "58270.00")
        )
        (detail,) = self.get(sources=True, bucket="pending").json()["results"]
        self.assertEqual(
            (detail["source_id"], detail["amount"], detail["source_kind"]),
            (batch.pk, "35.00", "pending_labor"),
        )
        # 旧档仅能证明当时确有未分配行，不得用今天的批次倒填金额。
        del fiscal.snapshot["_pending_labor"]
        fiscal.save(update_fields=("snapshot",))
        legacy = self.get().json()["totals"]
        self.assertIsNone(legacy["pending"])
        self.assertFalse(legacy["pending_complete"])
        (row,) = self.get(sources=True, bucket="pending").json()["results"]
        self.assertIsNone(row["amount"])
        self.assertIn("待归属", row["label"])

    def test_masked_month_source_rejected_even_with_report_grant(self):
        self.operator(
            "cost_mask",
            company=True,
            hidden={"pm.month_result": set(BASE_FIELDS["pm.month_result"]) - {"labor_cost"}},
        )
        self.login("cost_mask")
        self.assertEqual(self.get().status_code, 403)
        self.assertEqual(self.get(sources=True).status_code, 403)

    def test_archive_field_revocation_hides_company_amounts_and_raw_receipt_fields_are_checked(self):
        # 即使保留全公司项目授权，移除经营月报的全公司敏感字段后，只能读项目列。
        self.operator(
            "cost_no_summary", company=True, hidden={"finance.company_report": {"period_month", "sources"}}
        )
        self.login("cost_no_summary")
        result = self.get().json()
        self.assertFalse(result["company_visible"])
        self.assertEqual(result["totals"]["total"], "56920.00")
        self.assertIsNone(result["totals"]["company"])
        self.operator("cost_no_voucher", company=True, hidden={"finance.manual_expense": {"amount"}})
        self.login("cost_no_voucher")
        self.assertEqual(self.get(project_name=self.a.name).status_code, 403)
        self.assertEqual(self.get(sources=True, bucket="shared").status_code, 403)

    def test_project_and_company_scope_checked_on_every_read(self):
        # 部门财务获准明读两类费用原单，月报、项目和月结仍限本人所在部门。
        scoped = create_operator(
            admin=self.admin,
            catalog=get_catalog(),
            username="cost_scope",
            password=PASSWORD,
            department=self.department,
            department_ids=(self.department.pk,),
            rights=self.rights,
            menus=set(self.rights),
            company_resources={MAPPING, "finance.manual_expense", "finance.reimbursement"},
        )
        self.login(scoped.username)
        result = self.get().json()
        self.assertFalse(result["company_visible"])
        self.assertIsNone(result["totals"]["company"])
        self.assertIsNone(result["totals"]["pending"])
        self.assertEqual(result["totals"]["total"], "56920.00")
        self.assertEqual(self.get(sources=True, bucket="company").status_code, 403)
        Project.objects.filter(pk=self.b.pk).update(department=self.other)
        self.assertEqual(self.get().json()["count"], 1)
        self.assertEqual(self.get(sources=True, project_id=self.b.pk).status_code, 403)
        self.assertEqual(self.get(department_id=self.other.pk).status_code, 403)
        # 在另一项目过滤条件中查询未授权公司负担，不能由项目名反推出全公司金额。
        self.assertEqual(self.get(sources=True, bucket="pending", project_name=self.a.name).status_code, 403)
        # 现属本部门但冻结月报记录为外部门的项目仍不可读。
        altered = deepcopy(self.first.snapshot)
        next(p for p in altered["projects"] if p["project_id"] == self.a.pk)["department_id"] = self.other.pk
        self.first.snapshot = altered
        self.first.save(update_fields=("snapshot",))
        self.assertEqual(self.get().json()["count"], 0)
        self.assertEqual(self.get(sources=True, project_id=self.a.pk).status_code, 403)
