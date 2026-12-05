"""报销草稿保存、金额对账、原子性与隔离预览回归。"""

import re
from copy import deepcopy
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.middleware.csrf import get_token
from django.test import Client as HttpClient, RequestFactory, TestCase, override_settings

from apps.finance.models import Reimbursement, ReimbursementLine
from apps.finance.services.reimbursements import get_reimbursement, list_reimbursements, record_reimbursement
from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.finance_input_models import ExpenseInput
from apps.pm.models import Client, Project


MONTH = date(2026, 11, 1)
REIMBURSEMENT_DATE = date(2026, 11, 12)
PREVIEW_URL = "/api/preview/reimbursements/"


class ReimbursementTests(TestCase):
    """用合成主档验证真实服务及隔离表单入口。"""

    def setUp(self):
        self.department = Department.objects.create(code="FIN-ADMIN", name="测试行政部")
        self.applicant = Employee.objects.create(full_name="测试报销人")
        customer = Client.objects.create(
            client_code="C2026110001", code_month=MONTH, sequence_no=1, name="测试客户",
            create_request_key="reimbursement-customer", create_request_fingerprint="a" * 64,
        )
        self.project = Project.objects.create(
            client=customer, department=self.department, project_code="P2026110001", code_month=MONTH,
            sequence_no=1, starts_on=MONTH, name="测试项目", create_request_key="reimbursement-project",
            create_request_fingerprint="b" * 64,
        )

    def _request(self, **changes):
        data = {
            "company_name": "测试公司",
            "department_id": self.department.pk,
            "applicant_id": self.applicant.pk,
            "reimbursement_date": REIMBURSEMENT_DATE,
            "voucher_no": "BX-202611-1",
            "request_key": "reimbursement-1",
            "attachment_count": 2,
            "lines": [
                {
                    "project_id": self.project.pk, "category_code": "MANAGEMENT", "subcategory_code": "OFFICE",
                    "description": "样例办公用品", "invoice_count": 1, "amount": "0.10",
                    "month_reimbursement_total": "0", "month_budget": "0", "used_budget": "0",
                },
                {
                    "category_code": "MANAGEMENT", "subcategory_code": "TRAVEL",
                    "description": "样例部门差旅", "invoice_count": 0, "amount": "0.20",
                    "month_budget": "10", "used_budget": "3", "remark": "部门共同支出",
                },
            ],
        }
        return data | changes

    def test_multiple_items_preserve_amounts_budget_references_and_department_expense(self):
        row = record_reimbursement(**self._request())
        report = get_reimbursement(row.pk)
        self.assertEqual(report["status_code"], "DRAFT")
        self.assertEqual(report["total_amount"], "0.30")
        self.assertEqual(report["reimbursement_date"], REIMBURSEMENT_DATE.isoformat())
        line_one, line_two = report["lines"]
        self.assertEqual((line_one["project_id"], line_one["amount"], line_one["remaining_budget"]),
                         (self.project.pk, "0.10", "0.00"))
        self.assertEqual(line_one["month_reimbursement_total"], "0.00")
        self.assertEqual((line_two["project_id"], line_two["amount"], line_two["remaining_budget"]), (None, "0.20", "7.00"))
        self.assertIsNone(line_two["month_reimbursement_total"])
        self.assertEqual(line_two["remark"], "部门共同支出")
        self.assertEqual(
            sorted(ReimbursementLine.objects.values_list("amount", flat=True)), [Decimal("0.10"), Decimal("0.20")],
        )
        recorded = list_reimbursements()
        self.assertEqual(recorded["count"], 1)
        self.assertEqual(recorded["page"], 1)
        self.assertEqual(recorded["results"][0]["id"], row.pk)
        self.assertEqual(recorded["results"][0]["total_amount"], "0.30")
        self.assertFalse(ExpenseInput.objects.exists())

    def test_exact_retry_returns_original_and_changed_request_or_duplicate_voucher_is_rejected(self):
        data = self._request()
        first = record_reimbursement(**data)
        replay = record_reimbursement(**deepcopy(data))
        self.assertEqual(first.pk, replay.pk)
        equivalent = deepcopy(data)
        equivalent["lines"][0]["month_budget"] = "0.00"
        self.assertEqual(record_reimbursement(**equivalent).pk, first.pk)
        with self.assertRaises(ValidationError):
            record_reimbursement(**(data | {"attachment_count": 3}))
        with self.assertRaises(ValidationError):
            record_reimbursement(**(data | {"request_key": "different-request"}))
        second = record_reimbursement(**(data | {"request_key": "different-company", "company_name": "另一家公司"}))
        self.assertNotEqual(second.pk, first.pk)
        self.assertEqual(Reimbursement.objects.count(), 2)
        self.assertEqual(ReimbursementLine.objects.count(), 4)

    def test_invalid_nested_rows_or_foreign_keys_leave_no_header_or_detail(self):
        data = self._request()
        good, last = data["lines"]
        invalid_rows = (
            last | {"unexpected": "未知字段"},
            last | {"category_code": "UNKNOWN"},
            last | {"amount": "0.201"},
            last | {"project_id": 9999999},
        )
        for invalid in [*(data | {"lines": [good, line]} for line in invalid_rows),
                        data | {"department_id": 9999999}, data | {"applicant_id": 9999999}]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValidationError):
                    record_reimbursement(**invalid)
                self.assertFalse(Reimbursement.objects.exists())
                self.assertFalse(ReimbursementLine.objects.exists())
                self.assertFalse(ExpenseInput.objects.exists())

    def test_other_expense_requires_its_own_remark_and_old_requests_can_replay(self):
        first, last = self._request()["lines"]
        last = {**last, "subcategory_code": "OTHER", "remark": "　 "}
        body = self._request(lines=[{**first, "remark": "这是第一行的用途"}, last])
        with self.assertRaises(ValidationError) as problem:
            record_reimbursement(**body)
        self.assertIn("lines.2.remark", problem.exception.message_dict)
        self.assertFalse(Reimbursement.objects.exists())
        # 构造规则上线以前成功写入的凭证，用相同请求重送，只返回原单。
        with patch("apps.finance.services.reimbursements.require_other_remarks"):
            old = record_reimbursement(**body)
        self.assertEqual(record_reimbursement(**body).pk, old.pk)
        with self.assertRaises(ValidationError):
            record_reimbursement(**body, draft=old)
        body["lines"][1]["remark"] = "临时租借样衣运费"
        record_reimbursement(**body, draft=old)
        self.assertEqual(old.lines.get(line_no=2).remark, "临时租借样衣运费")

    def test_detail_insert_failure_rolls_back_header_and_allows_retry(self):
        data = self._request()
        with patch.object(ReimbursementLine.objects, "bulk_create", side_effect=IntegrityError("合成写入失败")):
            with self.assertRaises(IntegrityError):
                record_reimbursement(**data)
        self.assertFalse(Reimbursement.objects.exists())
        self.assertFalse(ReimbursementLine.objects.exists())
        row = record_reimbursement(**data)
        self.assertEqual(get_reimbursement(row.pk)["total_amount"], "0.30")

    @override_settings(ROOT_URLCONF="apps.pm.tests.business_browser_urls", MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_options_record_list_detail_and_reject_unknown_nested_field(self):
        test_database = settings.DATABASES["default"]["NAME"]
        http = HttpClient(enforce_csrf_checks=True)
        csrf_request = RequestFactory().get("/")
        csrf_token = get_token(csrf_request)
        http.cookies[settings.CSRF_COOKIE_NAME] = csrf_request.META["CSRF_COOKIE"]
        body = self._request(reimbursement_date=REIMBURSEMENT_DATE.isoformat())
        with patch("apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(test_database))):
            options = http.get(PREVIEW_URL + "options/")
            self.assertEqual(options.status_code, 200)
            self.assertIn({"id": self.department.pk, "name": self.department.name}, options.json()["departments"])
            self.assertIn({"id": self.project.pk, "name": self.project.name}, options.json()["projects"])
            self.assertEqual(http.post(PREVIEW_URL, body, content_type="application/json").status_code, 403)
            post_options = {"content_type": "application/json", "HTTP_X_CSRFTOKEN": csrf_token}
            invalid = body | {"lines": [*body["lines"], body["lines"][-1] | {"extra": True}]}
            self.assertEqual(http.post(PREVIEW_URL, invalid, **post_options).status_code, 400)
            self.assertFalse(Reimbursement.objects.exists())
            response = http.post(PREVIEW_URL, body, **post_options)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
            created = response.json()
            listed = http.get(PREVIEW_URL)
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(listed.json()["results"][0]["id"], created["id"])
            detail = http.get(f"{PREVIEW_URL}{created['id']}/")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json(), created)
            self.assertEqual(http.get(PREVIEW_URL, REMOTE_ADDR="192.0.2.1").status_code, 404)
        self.assertFalse(ExpenseInput.objects.exists())
