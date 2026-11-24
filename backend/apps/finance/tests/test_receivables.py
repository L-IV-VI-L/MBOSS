"""真实业务服务的首轮应收、回款更正和并发守恒回归。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
from threading import Barrier
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase, skipUnlessDBFeature

from apps.finance.models import Receivable, ReceivableAllocation
from apps.finance.services.receivables import (
    allocate_receivable, complete_receivable, confirm_receivable, get_receivable, import_opening_receivables,
    list_receivables, preview_receivable_allocation, record_receivable, reverse_receivable,
)
from apps.finance.tests.receivables_preview_urls import collection
from apps.org.models import Department
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Client, ConfirmationStatus, Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.tests.finance_preview_urls import project_receipts


OCT = date(2026, 10, 1)
NOV = date(2026, 11, 1)
DEC = date(2026, 12, 1)


class ReceivableFixtures:
    def create_projects(self):
        department = Department.objects.create(code="finance", name="财务部")
        client = Client.objects.create(client_code="C2026100001", code_month=OCT, sequence_no=1, name="合成客户",
                                       create_request_key="ar-client", create_request_fingerprint="c" * 64)
        return [Project.objects.create(
            client=client, department=department, project_code=f"P202610000{n}", code_month=OCT, sequence_no=n,
            starts_on=OCT, name=f"合成品牌{n}", create_request_key=f"ar-project-{n}", create_request_fingerprint="p" * 64,
        ) for n in (1, 2)]

    def create_receivable(self, project, key, amount="1000"):
        draft = record_receivable(project_id=project.pk, request_key=key, receivable_no=key, amount=amount,
                                  recognized_on=OCT, due_on=date(2026, 10, 31), source_record_key=key)
        return confirm_receivable(draft.pk)

    def cash(self, project, key, on, amount, *, related=None, prior=None, confirm=True, document=None, source=None,
             source_version=None):
        facts = record_settlement_feedback(
            project_id=project.pk, feedback_key=key, business_period_month=OCT, settlement_period_month=on.replace(day=1),
            feedback_kind_code=SettlementFeedback.Kind.REFUND if related else SettlementFeedback.Kind.COLLECTION,
            financial_record_key=document or key, related_financial_record_key=related,
            occurred_at=datetime.combine(on, datetime.min.time(), ZoneInfo("Asia/Shanghai")), source_record_key=source or key,
            source_version_key=source_version or ("2" if prior else "1"), source_system_code="FINANCE", collection_amount=amount,
            supersedes_id=prior.pk if prior else None, correction_reason="更正确认的到账" if prior else None,
        )
        return confirm_settlement_feedback(facts.pk) if confirm else facts


class ReceivableTests(ReceivableFixtures, TestCase):
    def setUp(self):
        self.project, self.other = self.create_projects()

    def test_cross_month_allocations_and_refund_reversal_preserve_dates_and_balances(self):
        row = self.create_receivable(self.project, "AR-001")
        cash_one = self.cash(self.project, "TX-001", NOV, "300")
        cash_two = self.cash(self.project, "TX-002", DEC, "500")
        refund_day = date(2026, 12, 20)
        first = preview_receivable_allocation(row.pk, receipt_id=cash_one.pk, effective_on=NOV, amount="300")
        self.assertEqual(first, {"receipt_available": "300.00", "amount": "300.00",
                                 "max_allocatable": "300.00", "remaining_balance": "700.00"})
        self.assertFalse(row.movements.exists())
        allocate_receivable(row.pk, request_key="apply-one", receipt_id=cash_one.pk, effective_on=NOV, amount="300")
        second = preview_receivable_allocation(row.pk, receipt_id=cash_two.pk, effective_on=DEC, amount="500")
        self.assertEqual(second["remaining_balance"], "200.00")
        allocation = allocate_receivable(row.pk, request_key="apply-two", receipt_id=cash_two.pk,
                                         effective_on=DEC, amount="500")
        refund = self.cash(self.project, "RF-001", refund_day, "-100", related="TX-002")
        reversal = reverse_receivable(row.pk, request_key="reverse-1", allocation_id=allocation.pk,
                                      effective_on=refund_day, amount="100", refund_id=refund.pk)
        self.assertEqual(reversal.original_id, allocation.pk)
        self.assertEqual(reversal.refund_id, refund.pk)
        third_receipt = self.cash(self.project, "TX-003", refund_day, "50")
        after_refund = preview_receivable_allocation(row.pk, receipt_id=third_receipt.pk,
                                                    effective_on=refund_day, amount="50")
        self.assertEqual(after_refund, {"receipt_available": "50.00", "amount": "50.00",
                                        "max_allocatable": "50.00", "remaining_balance": "250.00"})
        exhausted = preview_receivable_allocation(row.pk, receipt_id=cash_two.pk, effective_on=refund_day, amount="1")
        self.assertEqual(exhausted, {"receipt_available": "0.00", "amount": "1.00",
                                     "max_allocatable": "0.00", "remaining_balance": None})
        due = get_receivable(row.pk, as_of=date(2026, 10, 31))
        self.assertEqual((due["balance"], due["age_days"], due["overdue_days"], due["aging_bucket"]),
                         ("1000.00", 30, 0, "CURRENT"))
        for day, balance, bucket in [
            (NOV, "700.00", "DAYS_01_30"), (date(2026, 12, 1), "200.00", "DAYS_31_60"),
            (refund_day, "300.00", "DAYS_31_60"),
        ]:
            report = list_receivables(project_id=self.project.pk, as_of=day)
            self.assertEqual(report["results"][0]["balance"], balance)
            self.assertEqual(report["totals"]["buckets"][bucket], balance)
        with self.assertRaisesMessage(ValidationError, "退款凭据"):
            reverse_receivable(row.pk, request_key="refund-again", allocation_id=allocation.pk,
                               effective_on=refund_day, amount="1", refund_id=refund.pk)
        with self.assertRaisesMessage(ValidationError, "到账可用"):
            allocate_receivable(row.pk, request_key="refund-reused", receipt_id=cash_two.pk,
                                effective_on=refund_day, amount="1")

    def test_duplicate_requests_remain_idempotent_and_amounts_cannot_overdraw(self):
        row = self.create_receivable(self.project, "AR-001", "60")
        repeat = self.create_receivable(self.project, "AR-001", "60.00")
        self.assertEqual(row.pk, repeat.pk)
        with self.assertRaisesMessage(ValidationError, "相同请求"):
            self.create_receivable(self.project, "AR-001", "61")
        receipt = self.cash(self.project, "TX-001", NOV, "100")
        first = allocate_receivable(row.pk, request_key="replay", receipt_id=receipt.pk, amount="60", effective_on=NOV)
        second = allocate_receivable(row.pk, request_key="replay", receipt_id=receipt.pk,
                                     amount="60.00", effective_on=NOV)
        self.assertEqual(first.pk, second.pk)
        with self.assertRaisesMessage(ValidationError, "相同请求"):
            allocate_receivable(row.pk, request_key="replay", receipt_id=receipt.pk, amount="61", effective_on=NOV)
        with self.assertRaisesMessage(ValidationError, "应收可用"):
            allocate_receivable(row.pk, request_key="over-ar", receipt_id=receipt.pk, amount="1", effective_on=NOV)
        other = self.create_receivable(self.project, "AR-002")
        with self.assertRaisesMessage(ValidationError, "到账可用"):
            allocate_receivable(other.pk, request_key="over-cash", receipt_id=receipt.pk, amount="41", effective_on=NOV)
        cross_project = self.create_receivable(self.other, "AR-003")
        with self.assertRaises(ValidationError):
            allocate_receivable(cross_project.pk, request_key="cross-ar", receipt_id=receipt.pk,
                                amount="1", effective_on=NOV)
        reversal = reverse_receivable(row.pk, request_key="undo", allocation_id=first.pk, amount="60", effective_on=DEC)
        replay = reverse_receivable(row.pk, request_key="undo", allocation_id=first.pk, amount="60", effective_on=DEC)
        self.assertEqual(reversal.pk, replay.pk)
        with self.assertRaisesMessage(ValidationError, "可冲回范围"):
            reverse_receivable(row.pk, request_key="undo-again", allocation_id=first.pk, amount="1", effective_on=DEC)

    def test_opening_incomplete_items_excluded_from_aged_balance_and_can_be_completed(self):
        row, accepted = import_opening_receivables(project_id=self.project.pk, opening_as_of=NOV, rows=[
            {"request_key": "pending", "receivable_no": "开账未补齐", "amount": "100"},
            {"request_key": "ready", "receivable_no": "待确认开账", "amount": "200", "recognized_on": OCT,
             "due_on": date(2026, 10, 31), "source_record_key": "BOOK-2"},
        ])
        self.assertEqual(row.status_code, ConfirmationStatus.INCOMPLETE)
        with self.assertRaisesMessage(ValidationError, "须补齐"):
            confirm_receivable(row.pk)
        confirm_receivable(accepted.pk)
        self.assertEqual(list_receivables(project_id=self.project.pk, as_of=OCT)["total_count"], 0)
        report = list_receivables(project_id=self.project.pk, as_of=NOV)
        self.assertEqual(report["totals"]["pending_count"], 1)
        self.assertEqual(report["totals"]["outstanding"], "200.00")
        completed = complete_receivable(row.pk, recognized_on=OCT, due_on=OCT, source_record_key="BOOK-1")
        self.assertEqual(completed.status_code, ConfirmationStatus.DRAFT)
        confirm_receivable(row.pk)
        self.assertEqual(list_receivables(project_id=self.project.pk, as_of=NOV)["totals"]["outstanding"], "300.00")
        self.assertEqual(get_receivable(row.pk, as_of=NOV)["aging_bucket"], "DAYS_31_60")

    def test_opening_preview_maps_blank_import_fields_to_pending(self):
        request = RequestFactory().post("/api/preview/receivables/", data={
            "project_id": self.project.pk, "request_key": "blank", "receivable_no": "期初缺资料",
            "amount": "50", "opening_as_of": NOV.isoformat(), "recognized_on": "", "due_on": "",
            "source_record_key": "",
        }, content_type="application/json")
        # 内存库只测试适配层，隔离库限定和 CSRF 由共享预览入口校验。
        response = collection.__wrapped__(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["status_code"], ConfirmationStatus.INCOMPLETE)

    def test_project_receipts_list_separates_confirmed_and_draft_versions(self):
        first = self.cash(self.project, "ORIGINAL", OCT, "240")
        old_draft = self.cash(self.project, "ORIGINAL", OCT, "210", prior=first, confirm=False)
        latest = self.cash(self.project, "ORIGINAL", OCT, "0", prior=old_draft, source_version="3", confirm=False)
        self.cash(self.other, "OTHER", OCT, "50")
        self.cash(self.project, "REFUND", NOV, "-20", related="ORIGINAL")
        request = RequestFactory().get("/api/preview/finance-sources/project-receipts/", {"project_id": self.project.pk})

        def states():
            report = json.loads(project_receipts.__wrapped__(request).content)
            self.assertEqual(report["total_count"], 3)
            return {item["id"]: (item["is_effective"], item["can_confirm"]) for item in report["items"]}

        self.assertEqual(states(), {first.pk: (True, False), old_draft.pk: (False, False), latest.pk: (False, True)})
        confirm_settlement_feedback(latest.pk)
        self.assertEqual(states(), {first.pk: (False, False), old_draft.pk: (False, False), latest.pk: (True, False)})

    def test_backdated_posting_does_not_overdraw_already_confirmed_future_allocations(self):
        row = self.create_receivable(self.project, "AR-001", "100")
        receipt = self.cash(self.project, "TX-001", NOV, "150")
        allocate_receivable(row.pk, request_key="future", receipt_id=receipt.pk, amount="80", effective_on=DEC)
        preview = preview_receivable_allocation(row.pk, receipt_id=receipt.pk, amount="20", effective_on=NOV)
        self.assertEqual(preview, {"receipt_available": "70.00", "amount": "20.00",
                                   "max_allocatable": "20.00", "remaining_balance": "80.00"})
        over = preview_receivable_allocation(row.pk, receipt_id=receipt.pk, amount="30", effective_on=NOV)
        self.assertEqual(over, {"receipt_available": "70.00", "amount": "30.00",
                                "max_allocatable": "20.00", "remaining_balance": None})
        with self.assertRaisesMessage(ValidationError, "应收可用"):
            allocate_receivable(row.pk, request_key="backdated", receipt_id=receipt.pk, amount="30", effective_on=NOV)
        self.assertEqual(get_receivable(row.pk, as_of=NOV)["balance"], "100.00")
        self.assertEqual(get_receivable(row.pk, as_of=DEC)["balance"], "20.00")

    def test_backdated_posting_cannot_overspend_the_same_receipt_after_other_receivable_allocates(self):
        first = self.create_receivable(self.project, "AR-001")
        second = self.create_receivable(self.project, "AR-002")
        receipt = self.cash(self.project, "TX-001", NOV, "100")
        allocate_receivable(first.pk, request_key="future", receipt_id=receipt.pk, amount="80", effective_on=DEC)
        proposed = preview_receivable_allocation(second.pk, receipt_id=receipt.pk, amount="20", effective_on=NOV)
        self.assertEqual(proposed, {"receipt_available": "20.00", "amount": "20.00",
                                    "max_allocatable": "20.00", "remaining_balance": "980.00"})
        with self.assertRaisesMessage(ValidationError, "到账可用"):
            allocate_receivable(second.pk, request_key="backdated", receipt_id=receipt.pk, amount="30", effective_on=NOV)
        allocate_receivable(second.pk, request_key="allowed", receipt_id=receipt.pk, amount="20", effective_on=NOV)
        self.assertEqual(get_receivable(second.pk, as_of=DEC)["balance"], "980.00")

    def test_source_document_cannot_be_confirmed_on_another_feedback_chain(self):
        row = self.create_receivable(self.project, "AR-001")
        receipt = self.cash(self.project, "TX-001", NOV, "100")
        allocate_receivable(row.pk, request_key="used", receipt_id=receipt.pk, amount="80", effective_on=NOV)
        with self.assertRaisesMessage(ValidationError, "原财务凭据"):
            self.cash(self.project, "OTHER-CHAIN", NOV, "100", document="tx-001")
        with self.assertRaisesMessage(ValidationError, "原财务凭据"):
            self.cash(self.other, "OTHER-PROJECT", NOV, "100", source="TX-001", source_version="2")
        self.assertEqual(SettlementFeedback.objects.filter(status_code=ConfirmationStatus.CONFIRMED).count(), 1)
        allocate_receivable(row.pk, request_key="same-cash", receipt_id=receipt.pk, amount="20", effective_on=NOV)

    def test_receipt_revision_must_wait_for_the_original_allocation_to_be_reversed(self):
        row = self.create_receivable(self.project, "AR-001")
        receipt = self.cash(self.project, "TX-001", NOV, "100")
        original = allocate_receivable(row.pk, request_key="used", receipt_id=receipt.pk, amount="80", effective_on=NOV)
        corrected = self.cash(self.project, "TX-001", NOV, "70", prior=receipt, confirm=False)
        with self.assertRaisesMessage(ValidationError, "到账仍有有效核销"):
            confirm_settlement_feedback(corrected.pk)
        reverse_receivable(row.pk, request_key="undo", allocation_id=original.pk, amount="80", effective_on=DEC)
        confirm_settlement_feedback(corrected.pk)
        with self.assertRaises(ValidationError):
            allocate_receivable(row.pk, request_key="old-version", receipt_id=receipt.pk, amount="1", effective_on=DEC)
        new = allocate_receivable(row.pk, request_key="confirmed-version", receipt_id=corrected.pk,
                                  amount="70", effective_on=DEC)
        self.assertEqual(new.receipt_id, corrected.pk)
        self.assertEqual(get_receivable(row.pk, as_of=NOV)["balance"], "920.00")
        self.assertEqual(get_receivable(row.pk, as_of=DEC)["balance"], "930.00")

    def test_total_scope_includes_rows_behind_the_first_page(self):
        for n in range(26):
            self.create_receivable(self.project, f"AR-{n}", "10")
        report = list_receivables(project_id=self.project.pk, as_of=NOV, page=2)
        self.assertEqual(report["total_count"], 26)
        self.assertEqual(len(report["results"]), 1)
        self.assertEqual(report["totals"]["outstanding"], "260.00")
        self.assertEqual(Receivable.objects.count(), 26)


class ConcurrentReceivableTests(ReceivableFixtures, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_confirmation_rejects_a_second_chain_even_across_projects(self):
        first_project, second_project = self.create_projects()
        first = self.cash(first_project, "TX-001", NOV, "100", source="bank-1", confirm=False)
        second = self.cash(second_project, "TX-002", NOV, "100", source="bank-1", source_version="2", confirm=False)
        barrier = Barrier(2)

        def submit(feedback_id):
            try:
                barrier.wait(timeout=10)
                confirm_settlement_feedback(feedback_id)
                return True
            except ValidationError as exc:
                self.assertIn("原财务凭据", str(exc))
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            confirmations = [executor.submit(submit, row.pk) for row in (first, second)]
            self.assertEqual(sorted(result.result(timeout=20) for result in confirmations), [False, True])
        self.assertEqual(SettlementFeedback.objects.filter(status_code=ConfirmationStatus.CONFIRMED).count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_simultaneous_claims_cannot_overdraw_one_receipt(self):
        project, _ = self.create_projects()
        ids = [self.create_receivable(project, key).pk for key in ("AR-001", "AR-002")]
        receipt = self.cash(project, "TX-001", NOV, "100")
        barrier = Barrier(2)

        def submit(row_id):
            try:
                barrier.wait(timeout=10)
                allocate_receivable(row_id, request_key=f"apply-{row_id}", receipt_id=receipt.pk, amount="70",
                                    effective_on=NOV)
                return True
            except ValidationError as exc:
                self.assertIn("到账可用余额", str(exc))
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = [executor.submit(submit, row_id) for row_id in ids]
            self.assertEqual(sorted(claim.result(timeout=20) for claim in claims), [False, True])
        self.assertEqual(ReceivableAllocation.objects.count(), 1)
