"""实播时薪独立读取参与段，并在归档、重算、工资采用及经办权限上保持相同口径。"""
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft, trial_configuration
from apps.hr.services.payroll import create_payroll_batch, prepare_payroll
from apps.hr.services.performance_inputs import performance_input_sources_need_review
from apps.hr.services.performance_results import get_performance_item_amounts, get_performance_item_snapshot
from apps.hr.tests import test_performance_inputs as fx
from apps.hr.tests.test_custom_commission_month import wages
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.pm.services.operations import (confirm_live_participant, confirm_live_session, record_live_participant,
                                         record_live_session, record_project_member, revise_live_participant, revise_live_session)
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CommissionHoursTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)
        cls.config = {"inputs": [{"key": "duration", "source": "HOURS"}],
                      "calculation": {"type": "HOURLY", "input": "duration", "hourly_rate": "6"},
                      "distribution": {"mode": "INDEPENDENT"}}
        draft = save_draft(project_id=cls.room.project_id, actor_id=None, data={
            "name": "实播时薪", "role_code": "HOST", "effective_month": "2026-11",
            "configuration": cls.config, "sample_inputs": {"duration": "1.5"},
        })
        cls.rule = publish_rule(project_id=cls.room.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)

    def segment(self, key, start, seconds, *, confirm=True, session_start=None):
        end = start + timedelta(seconds=seconds)
        session = confirm_live_session(record_live_session(
            project_room_id=self.room.pk, session_key=key, business_date=(session_start or start).date(),
            actual_start_at=session_start or start, actual_end_at=end,
        ).pk)
        segment = record_live_participant(session_id=session.pk, member_id=self.room_member.pk,
                                          employee_id=self.host.employee_id, role_code="HOST", joined_at=start,
                                          left_at=end, performance_share="0.6")
        return confirm_live_participant(segment.pk) if confirm else segment

    def test_cross_month_overlaps_drafts_half_cent_and_payroll(self):
        # 场次归十一月。参与人十二月才接班，三秒仍计入十一月，最终落分。
        start = self.start.replace(day=30, hour=23, minute=59, second=59)
        midnight = self.segment("cross-month", start + timedelta(minutes=2), 3, session_start=start)
        overlap = self.segment("overlap", self.start + timedelta(minutes=10), 60)
        self.segment("draft", self.end + timedelta(hours=1), 100, confirm=False)
        self.segment("later", start + timedelta(days=1), 200)
        control = record_project_member(project_id=self.room.project_id, project_room_id=self.room.pk,
                                        employee_id=self.host.employee_id, role_code="CONTROL", valid_from=fx.MONTH)
        confirm_live_participant(record_live_participant(session_id=self.session.pk, member_id=control.pk,
            employee_id=self.host.employee_id, role_code="CONTROL", joined_at=self.start, left_at=self.end).pk)
        preview = review_month(self.room_member, fx.MONTH)
        evidence = preview["evidence"]
        self.assertEqual(evidence["inputs"], {"personal_live_seconds": "3603"})
        self.assertEqual(evidence["attributions"], [])
        self.assertEqual(evidence["live_participant_ids"], sorted([self.participant.pk, midnight.pk, overlap.pk]))
        self.assertEqual(preview["amount"], "6.01")
        item = review_month(self.room_member, fx.MONTH, version=preview["version"])
        source = item.performance_input
        self.assertEqual(source.extra_source_manifest["personal_live_seconds"]["duration_seconds"], 3603)
        self.assertCountEqual(source.hour_segments.values_list("participant_id", flat=True), evidence["live_participant_ids"])
        self.assertEqual(get_performance_item_snapshot(item)["live_participant_ids"], evidence["live_participant_ids"])
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("6.01"))
        self.assertFalse(performance_input_sources_need_review(source.pk))
        self.assertEqual(review_month(self.room_member, fx.MONTH, version=preview["version"]).pk, item.pk)
        batch = create_payroll_batch(batch_code="LIVE-SECONDS", period_month=fx.MONTH,
                                     business_period_start=fx.MONTH, business_period_end=fx.NEXT_MONTH)
        self.assertTrue(prepare_payroll(batch_id=batch.pk, employment_id=self.host.pk, attendance_id=wages(self.host).pk,
                                       performance_ids=[item.pk]).pk)

    def test_revision_and_late_participation_invalidate_input_and_stale_confirmation(self):
        preview = review_month(self.room_member, fx.MONTH)
        item = review_month(self.room_member, fx.MONTH, version=preview["version"])
        revision = revise_live_participant(self.participant.pk, member_id=self.room_member.pk, joined_at=self.start,
                                           left_at=self.start + timedelta(minutes=30), performance_share="0.6",
                                           correction_reason="核对实际结束时间")
        self.assertFalse(performance_input_sources_need_review(item.performance_input_id))
        confirm_live_participant(revision.pk)
        self.assertTrue(performance_input_sources_need_review(item.performance_input_id))
        batch = create_payroll_batch(batch_code="LIVE-REVIEW", period_month=fx.MONTH,
                                     business_period_start=fx.MONTH, business_period_end=fx.NEXT_MONTH)
        with self.assertRaises(ValidationError):
            prepare_payroll(batch_id=batch.pk, employment_id=self.host.pk, attendance_id=wages(self.host).pk,
                            performance_ids=[item.pk])
        revised = review_month(self.room_member, fx.MONTH)
        self.assertEqual(revised["amount"], "3.00")
        self.assertTrue(revised["needs_reason"])
        self.segment("late", self.end + timedelta(hours=2), 3600)
        with self.assertRaises(ValidationError):
            review_month(self.room_member, fx.MONTH, version=revised["version"], reason="复核")
        current = review_month(self.room_member, fx.MONTH)
        new_item = review_month(self.room_member, fx.MONTH, version=current["version"], reason="复核实际场次")
        self.assertEqual(new_item.supersedes_id, item.pk)
        self.assertEqual(get_performance_item_amounts(new_item).net_amount, Decimal("9.00"))
        self.segment("late-again", self.end + timedelta(days=1), 3600)
        self.assertTrue(performance_input_sources_need_review(new_item.performance_input_id))

    def test_no_segments_and_hour_based_sample_boundaries(self):
        with self.assertRaisesMessage(ValidationError, "已确认的实播参与段"):
            review_month(self.room_member, fx.NEXT_MONTH)
        config = self.config | {"calculation": {"type": "CONDITIONAL", "input": "duration", "branches": [
            {"upper": "0.5", "inclusive": True, "calculation": {"type": "FIXED", "amount": "0"}},
            {"upper": None, "calculation": self.config["calculation"]},
        ]}}
        self.assertEqual(trial_configuration(config, {"duration": "0.5"})["amount"], "0.00")
        self.assertEqual(trial_configuration(config, {"duration": "1.5"})["amount"], "9.00")

    def test_revised_session_invalidates_old_participant_even_without_a_new_segment(self):
        preview = review_month(self.room_member, fx.MONTH)
        item = review_month(self.room_member, fx.MONTH, version=preview["version"])
        revised = revise_live_session(self.session.pk, actual_start_at=self.start, actual_end_at=self.end,
                                      business_date=fx.NEXT_MONTH, correction_reason="更正实播业务日")
        self.assertFalse(performance_input_sources_need_review(item.performance_input_id))
        confirm_live_session(revised.pk)
        self.assertTrue(performance_input_sources_need_review(item.performance_input_id))
        with self.assertRaisesMessage(ValidationError, "已确认的实播参与段"):
            review_month(self.room_member, fx.MONTH)

    def test_visible_and_masked_time_fields_for_picker_and_direct_requests(self):
        project = self.projects[0]
        admin = User.objects.create_superuser("hour-admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        rights = {"hr.project_plan": "view review_month", "hr.commission_scheme": "view", "hr.scheme_choice": "view",
                  "pm.project": "view", "pm.project_room": "view", "pm.member": "view", "pm.participant": "view"}
        for masked in (False, True):
            user = create_operator(admin=admin, catalog=catalog, username=f"hours{int(masked)}", password=PASSWORD,
                                   department=project.department, department_ids=(project.department_id,),
                                   rights=rights, menus=(), read_fields={"pm.participant": ("id",)} if masked else {})
            client = Client(enforce_csrf_checks=True)
            sign_in(client, user.username)
            query = {"project_id": project.pk, "period_month": "2026-11", "role_code": "HOST"}
            response = client.get(f"/api/hr/custom-commission-rules/{self.rule.pk}/review-members/", query)
            self.assertEqual(response.status_code, 403 if masked else 200, response.content)
            response = submit(client, "/api/hr/custom-commission/month-review/", {
                "member_id": self.room_member.pk, "period_month": "2026-11",
            })
            self.assertEqual(response.status_code, 403 if masked else 200, response.content)


class MixedHoursTests(MonthlyRoiFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def test_hours_gate_and_gsv_plus_hourly_share_confirmed_facts(self):
        config = {
            "inputs": [{"key": "time", "source": "HOURS", "minimum": "0.5"}, {"key": "sales", "source": "PERSONAL_GSV"}],
            "distribution": {"mode": "INDEPENDENT"},
            "calculation": {"type": "CONDITIONAL", "input": "time", "branches": [
                {"upper": "0.75", "inclusive": True, "calculation": {"type": "FIXED", "amount": "1"}},
                {"upper": None, "calculation": {"type": "ADD",
                    "left": {"type": "PERCENT_OF", "input": "sales", "percent": "1"},
                    "right": {"type": "HOURLY", "input": "time", "hourly_rate": "30"}}},
            ]},
        }
        sample = {"time": "1", "sales": "6000"}
        total = trial_configuration(config, sample)["amount"]
        self.assertEqual(total, "90.00")
        self.assertEqual(trial_configuration(config, sample | {"time": "0.75"})["amount"], "1.00")
        with self.assertRaisesMessage(ValidationError, "没有命中"):
            trial_configuration(config, sample | {"time": "0.49999999"})
        draft = save_draft(project_id=self.room.project_id, actor_id=None, data={
            "name": "个人销售与时薪", "role_code": "HOST", "effective_month": "2026-11",
            "configuration": config, "sample_inputs": sample,
        })
        publish_rule(project_id=self.room.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)
        self.segment(1, "4000", None)
        self.segment(2, "2000", None)
        preview = review_month(self.room_member, fx.MONTH)
        self.assertEqual(preview["amount"], total)
        self.assertEqual(preview["evidence"]["live_participant_ids"], [self.participant.pk])
        item = review_month(self.room_member, fx.MONTH, version=preview["version"])
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal(total))
