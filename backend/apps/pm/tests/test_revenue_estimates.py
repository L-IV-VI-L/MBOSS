"""使用已确认收费历史验证独立项目收入预估及复核。"""

import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.org.models import Department
from apps.pm.finance_input_models import MonthlyFinanceInput, ProjectRevenueEstimate, SettlementFeedback
from apps.pm.models import Client, ConfirmationStatus, MonthlyMetric, MonthResult, Project, ProjectTerms, ProjectVersion
from apps.pm.services.project_lifecycle import revise_project_terms
from apps.pm.services.revenue_estimates import (
    calculate_project_revenue_estimate, confirm_project_revenue_estimate, get_revenue_estimate_context,
    record_project_revenue_estimate,
)
from apps.pm.tests.finance_preview_urls import estimate_confirm, estimate_detail, estimate_trial, revenue_estimates


class ProjectRevenueEstimateTests(TestCase):
    """核对计费方式、半开区间、幂等、证据及实际财务数据的边界。"""

    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 11, 1)
        cls.start, cls.change, cls.end = (cls.month.replace(day=value) for value in (4, 15, 23))
        dept = Department.objects.create(code="revenue", name="运营")
        client = Client.objects.create(
            client_code="C2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="estimate-client", create_request_fingerprint="a" * 64, name="收入预估客户",
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=cls.month, sequence_no=1,
            create_request_key="estimate-project", create_request_fingerprint="b" * 64,
            name="收入预估品牌", department=dept, starts_on=cls.start, ends_on=cls.end,
        )
        cls.project_version = ProjectVersion.objects.create(
            project=cls.project, revision_no=1, department=dept, department_name_snapshot=dept.name,
            effective_from_at=datetime(2026, 11, 4, tzinfo=ZoneInfo("Asia/Shanghai")),
            project_name_snapshot=cls.project.name, project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        cls.first = ProjectTerms.objects.create(
            project=cls.project, valid_from=cls.start, revision_no=1, base_service_fee="1000.00",
            commission_kind_code="RATE", commission_rate="0.025", terms_reference="合同 A",
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.second = revise_project_terms(
            project_id=cls.project.pk, effective_on=cls.change, terms_reference="合同 B", base_service_fee="1200.00",
            commission_kind_code="RATE", commission_rate="0.03", settlement_rate="0.04",
        )

    def context(self):
        return get_revenue_estimate_context(project_id=self.project.pk, period_month=self.month)

    def inputs(self, context):
        return [
            {
                "segment_key": item["key"], "method": method, "service_fee_amount": fee,
                "service_fee_basis": f"折算依据{index}", "basis_amount": base, "basis_reference": f"计费依据{index}",
            }
            for index, (item, method, fee, base) in enumerate(zip(
                context["layout"]["segments"], ["COMMISSION_RATE", "SETTLEMENT_RATE"], ["300.00", "200.00"], ["1000", "2000"],
                strict=True,
            ), start=1)
        ]

    def kwargs(self, context=None):
        context = context or self.context()
        return {
            "project_id": self.project.pk, "period_month": self.month,
            "layout_token": context["layout_token"], "inputs": self.inputs(context),
        }

    def test_estimate_uses_selected_distinct_rates_and_manual_fee_in_effective_window(self):
        context = self.context()
        segments = context["layout"]["segments"]
        self.assertEqual([(item["starts_on"], item["ends_before"]) for item in segments], [
            ("2026-11-04", "2026-11-15"), ("2026-11-15", "2026-11-24"),
        ])
        self.assertEqual([item["terms"][0]["id"] for item in segments], [self.first.pk, self.second.pk])
        data = self.kwargs(context)
        result = calculate_project_revenue_estimate(**data)
        self.assertEqual(result["estimated_amount"], "605.00")
        self.assertEqual([item["estimated_amount"] for item in result["segments"]], ["325.00", "280.00"])
        self.assertEqual([item["applied_rate"] for item in result["segments"]], ["0.025", "0.04"])
        self.assertFalse(ProjectRevenueEstimate.objects.exists())
        record = record_project_revenue_estimate(**data, request_key="verify-revenue")
        self.assertEqual(record.status_code, ConfirmationStatus.DRAFT)
        self.assertEqual(record_project_revenue_estimate(**data, request_key="verify-revenue").pk, record.pk)
        data["inputs"][0]["service_fee_amount"] = "350"
        with self.assertRaises(ValidationError):
            record_project_revenue_estimate(**data, request_key="verify-revenue")
        reviewed = confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=record.pk)
        self.assertEqual((reviewed.status_code, reviewed.estimated_amount), ("CONFIRMED", Decimal("605.00")))
        self.assertFalse(SettlementFeedback.objects.exists())
        self.assertFalse(MonthlyFinanceInput.objects.exists())
        self.assertFalse(MonthResult.objects.exists())

    def test_gap_and_overlap_remain_explicit_and_do_not_report_a_partial_month_total(self):
        self.first.valid_to = self.month.replace(day=10)
        self.first.save(update_fields=["valid_to"])
        ProjectTerms.objects.create(
            project=self.project, valid_from=self.month.replace(day=17), valid_to=self.month.replace(day=20),
            revision_no=3, status_code="CONFIRMED", confirmed_at=timezone.now(),
        )
        context = self.context()
        data = {"project_id": self.project.pk, "period_month": self.month, "layout_token": context["layout_token"], "inputs": []}
        record = record_project_revenue_estimate(**data, request_key="gap-overlap")
        self.assertEqual((record.status_code, record.estimated_amount), ("INCOMPLETE", None))
        by_issue = {line["coverage_issue"]: line for line in record.calculation_snapshot["segments"] if line["coverage_issue"]}
        self.assertEqual(by_issue["MISSING_TERMS"]["starts_on"], "2026-11-10")
        self.assertEqual(by_issue["OVERLAPPING_TERMS"]["starts_on"], "2026-11-17")
        with self.assertRaises(ValidationError):
            confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=record.pk)

    def test_new_confirmed_terms_require_new_draft_but_old_reviewed_snapshot_is_replayable(self):
        initial = self.kwargs()
        original = record_project_revenue_estimate(**initial, request_key="reviewed")
        confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=original.pk)
        stale = record_project_revenue_estimate(
            **initial, request_key="stale", supersedes_id=original.pk, correction_reason="核对相同金额",
        )
        revise_project_terms(
            project_id=self.project.pk, effective_on=self.month.replace(day=20), terms_reference="合同 C",
            commission_kind_code="AMOUNT", commission_amount="85.00",
        )
        with self.assertRaises(ValidationError):
            confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=stale.pk)
        self.assertEqual(record_project_revenue_estimate(**initial, request_key="stale", supersedes_id=original.pk,
            correction_reason="核对相同金额").pk, stale.pk)
        unchanged = confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=original.pk)
        self.assertEqual(unchanged.estimated_amount, Decimal("605.00"))
        self.assertEqual(len(unchanged.calculation_snapshot["segments"]), 2)

        fresh = self.context()
        values = self.inputs({"layout": {"segments": fresh["layout"]["segments"][:2]}})
        values.append({"segment_key": fresh["layout"]["segments"][2]["key"], "method": "FIXED_COMMISSION",
            "service_fee_amount": "0", "service_fee_basis": "本段已核对为零", "basis_amount": "40",
            "basis_reference": "固定佣金人工折算表"})
        corrected = record_project_revenue_estimate(
            project_id=self.project.pk, period_month=self.month, layout_token=fresh["layout_token"],
            inputs=values, request_key="corrected", supersedes_id=stale.pk, correction_reason="采用合同 C",
        )
        self.assertEqual((corrected.revision_no, corrected.estimated_amount), (3, Decimal("645.00")))

    def test_confirmed_gsv_reference_caps_total_and_changes_invalidate_review(self):
        source = MonthlyMetric.objects.create(
            project=self.project, project_version=self.project_version, period_month=self.month, revision_no=1,
            source_system_code="MANUAL", source_record_key="fixture-gsv", source_version_key="1",
            final_gsv="2500.000000", live_duration_seconds=0, input_manifest_digest="c" * 64, input_manifest={},
            gsv_confirmation_note="人工确认的品牌 GSV", status_code="CONFIRMED", confirmed_at=timezone.now(),
        )
        data = self.kwargs()
        for entry in data["inputs"]:
            entry["gsv_source_id"] = source.pk
        exceeded = calculate_project_revenue_estimate(**data)
        self.assertIsNone(exceeded["estimated_amount"])
        self.assertEqual(exceeded["segments"][0]["issues"], ["GSV_BASE_EXCEEDED"])
        data["inputs"][1]["basis_amount"] = "1500"
        draft = record_project_revenue_estimate(**data, request_key="adopt-confirmed-gsv")
        self.assertEqual(draft.calculation_snapshot["segments"][0]["gsv_source"]["id"], source.pk)
        MonthlyMetric.objects.create(
            project=self.project, project_version=self.project_version, period_month=self.month, revision_no=2, supersedes=source,
            source_system_code="MANUAL", source_record_key="fixture-gsv", source_version_key="2", final_gsv="2500.000000",
            live_duration_seconds=0, input_manifest_digest="d" * 64, input_manifest={}, gsv_confirmation_note="更正版本",
            status_code="CONFIRMED", confirmed_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            confirm_project_revenue_estimate(project_id=self.project.pk, estimate_id=draft.pk)

    def test_preview_endpoint_trial_save_confirm_and_frozen_detail(self):
        factory = RequestFactory()
        query = {"project_id": self.project.pk, "period_month": self.month.isoformat()}
        context = json.loads(revenue_estimates.__wrapped__(factory.get("/preview", query)).content)
        data = {**self.kwargs(context), "period_month": self.month.isoformat()}
        preview = json.loads(estimate_trial.__wrapped__(factory.post("/preview", data, content_type="application/json")).content)
        self.assertEqual(preview["estimated_amount"], "605.00")
        created = json.loads(revenue_estimates.__wrapped__(factory.post(
            "/preview", {**data, "request_key": "api-revenue"}, content_type="application/json",
        )).content)
        verified = json.loads(estimate_confirm.__wrapped__(factory.post(
            "/preview", {"project_id": self.project.pk}, content_type="application/json",
        ), created["id"]).content)
        self.assertEqual(verified["status_code"], "CONFIRMED")
        saved = json.loads(estimate_detail.__wrapped__(factory.get("/preview", {"project_id": self.project.pk}), created["id"]).content)
        self.assertEqual(saved["snapshot"], preview)
