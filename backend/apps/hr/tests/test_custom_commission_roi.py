"""从已确认的个人参与段核对月 ROI、费率边界和正式绩效来源。"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.hr.services.performance_inputs import performance_input_sources_need_review
from apps.hr.tests import test_performance_inputs as fixture
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures


class CommissionRoiTests(MonthlyRoiFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        fixture.PerformanceInputTests.setUpTestData.__func__(cls)
        data = {
            "name": "按个人月 ROI 选档", "effective_month": "2026-11", "role_code": "HOST",
            "configuration": {
                "inputs": [{"key": "efficiency", "source": "ROI"}],
                "calculation": {"type": "CONDITIONAL", "input": "efficiency", "branches": [
                    {"upper": "2.2", "inclusive": True, "calculation": {"type": "FIXED", "amount": "10"}},
                    {"upper": None, "inclusive": False, "calculation": {"type": "FIXED", "amount": "20"}},
                ]}, "distribution": {"mode": "INDEPENDENT"},
            }, "sample_inputs": {"efficiency": "2.2"},
        }
        draft = save_draft(project_id=cls.room.project_id, actor_id=None, data=data)
        publish_rule(project_id=cls.room.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)

    def test_sum_of_confirmed_segments_selects_band_before_rounding(self):
        segments = [self.segment(1, "600", "1000"), self.segment(2, "6000.000001", "2000")]
        preview = review_month(self.room_member, fixture.MONTH)
        ratio = Decimal(preview["evidence"]["inputs"]["personal_month_roi"])
        self.assertGreater(ratio, Decimal("2.2"))
        self.assertLess(ratio, Decimal("2.20000001"))
        self.assertEqual(Decimal(preview["amount"]), Decimal("20"))
        item = review_month(self.room_member, fixture.MONTH, version=preview["version"])
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("20.00"))
        source = item.performance_input
        self.assertEqual(Decimal(source.extra_values["personal_month_roi"]["value"]), ratio)
        for metric in ("personal_gsv", "personal_ad_spend"):
            self.assertSetEqual(set(source.sources.filter(metric_code=metric).values_list("attribution_id", flat=True)),
                                {segment.pk for segment in segments})

    def test_zero_spend_does_not_confirm_a_commission(self):
        self.segment(1, "600", "0")
        self.segment(2, "6000", "0")
        with self.assertRaises(ValidationError):
            review_month(self.room_member, fixture.MONTH)


class PersonalCommissionCoverageTests(MonthlyRoiFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        fixture.PerformanceInputTests.setUpTestData.__func__(cls)

    def test_added_segment_invalidates_a_personal_gsv_only_result(self):
        from apps.hr.tests import test_monthly_roi
        data = {
            "name": "按个人月 GSV 提成", "effective_month": "2026-11", "role_code": "HOST",
            "configuration": {
                "inputs": [{"key": "sales", "source": "PERSONAL_GSV"}],
                "calculation": {"type": "PERCENT_OF", "input": "sales", "percent": "1"},
                "distribution": {"mode": "INDEPENDENT"},
            }, "sample_inputs": {"sales": "10000"},
        }
        draft = save_draft(project_id=self.room.project_id, actor_id=None, data=data)
        publish_rule(project_id=self.room.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)
        self.segment(1, "600", None)
        self.segment(2, "6000", None)
        preview = review_month(self.room_member, fixture.MONTH)
        item = review_month(self.room_member, fixture.MONTH, version=preview["version"])
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("66.00"))
        self.assertFalse(performance_input_sources_need_review(item.performance_input_id))
        test_monthly_roi.MonthlyRoiCoverageTests.extra_participant(self, self.room, "HOST", "新增实际参与场次")
        self.assertTrue(performance_input_sources_need_review(item.performance_input_id))
