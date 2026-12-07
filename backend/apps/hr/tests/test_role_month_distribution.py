"""正式结款归属、月中轮换的实播权重、并列奖及旧工资来源的版本边界。"""

from datetime import timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from apps.hr.models import PerformanceItem
from apps.hr.services.cooperation_templates import cooperation_templates
from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft
from apps.hr.services.employment import hire_employee
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.hr.services.performance_inputs import assert_performance_input_sources_current
from apps.pm.services import role_month_basis as basis
from apps.pm.services.operations import (
    record_project_member,
    record_live_session,
    confirm_live_session,
    record_live_participant,
    confirm_live_participant,
)
from . import test_performance_inputs as fx


class RoleMonthDistributionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def publish(self, configuration, samples):
        draft = save_draft(
            project_id=self.projects[0].pk,
            actor_id=None,
            data={
                "role_code": "HOST",
                "name": "归属验收",
                "effective_month": "2026-11",
                "configuration": configuration,
                "sample_inputs": samples,
            },
        )
        return publish_rule(project_id=draft.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)

    def sign(self, kind, settlement=None, amounts=None):
        pk = settlement.pk if settlement else None
        _, _, _, token = basis.prepare(self.projects[0], fx.MONTH, "HOST", kind, pk)
        return basis.confirm(
            self.projects[0],
            fx.MONTH,
            "HOST",
            kind,
            pk,
            token,
            "经理核对原始凭证",
            amounts or {},
            None,
            lambda *_: None,
        )

    def pay(self, member, **options):
        preview = review_month(member, fx.MONTH, **options)
        item = review_month(member, fx.MONTH, version=preview["version"], **options)
        self.assertEqual(Decimal(preview["amount"]), get_performance_item_amounts(item).net_amount)
        return item

    def test_personal_settlement_pending_replay_and_revision(self):
        rule = next(r for r in cooperation_templates() if r["code"] == "personal-share")
        self.publish(rule["configuration"], rule["sample_inputs"])
        source = fx.PerformanceInputTests._settlement(self, "personal-basis", settlement_amount="100000")
        options = {"settlement_id": source.pk, "note": "本项目当月确认结款"}
        self.sign("SETTLEMENT", source)
        with self.assertRaises(ValidationError):
            review_month(self.room_member, fx.MONTH, **options)
        employee = str(self.host.employee_id)
        original = self.sign("SETTLEMENT", source, {employee: "20000"})
        self.assertEqual(self.sign("SETTLEMENT", source, {employee: "20000"}).pk, original.pk)
        item = self.pay(self.room_member, **options)
        self.assertEqual(get_performance_item_amounts(item).net_amount, 800)
        self.assertEqual(self.pay(self.room_member, **options).pk, item.pk)
        with self.assertRaises(ValidationError):
            self.sign("SETTLEMENT", source, {employee: "100000.01"})
        self.sign("SETTLEMENT", source, {employee: "18000"})
        with self.assertRaises(ValidationError):
            assert_performance_input_sources_current(item.performance_input_id)
        updated = self.pay(self.room_member, **options, reason="按最新确认归属重算")
        self.assertEqual((updated.supersedes_id, get_performance_item_amounts(updated).net_amount), (item.pk, 720))
        self.assertEqual(get_performance_item_amounts(item).net_amount, 800)

    def test_cross_role_allocation_stale_preview_and_total(self):
        source = fx.PerformanceInputTests._settlement(self, "split-origin", settlement_amount="100000")
        project = self.projects[0]

        def manager(token, value):
            return basis.confirm(
                project,
                fx.MONTH,
                "MANAGER",
                "SETTLEMENT",
                source.pk,
                token,
                "确认经理归属",
                {str(self.manager.employee_id): value},
                None,
                lambda *_: None,
            )

        old = basis.prepare(project, fx.MONTH, "MANAGER", "SETTLEMENT", source.pk)[3]
        self.sign("SETTLEMENT", source, {str(self.host.employee_id): "20000"})
        with self.assertRaises(ValidationError):
            manager(old, "80000")
        token = basis.prepare(project, fx.MONTH, "MANAGER", "SETTLEMENT", source.pk)[3]
        with self.assertRaises(ValidationError):
            manager(token, "80000.01")
        manager(token, "80000")

    def test_ranked_personal_gsv_and_explicit_weighted_pool(self):
        rule = next(r for r in cooperation_templates() if r["code"] == "ranked-gsv")
        self.publish(rule["configuration"], rule["sample_inputs"])
        fx.PerformanceInputTests._attribution(self)
        self.sign("RANK")
        item = self.pay(self.room_member)
        self.assertEqual(get_performance_item_amounts(item).net_amount, Decimal("0.42"))
        assert_performance_input_sources_current(item.performance_input_id)

    def test_explicit_pool_requires_confirmed_hours(self):
        self.publish(
            {
                "inputs": [{"key": "base", "source": "PROJECT_SETTLEMENT"}],
                "distribution": {"mode": "WEIGHTED"},
                "calculation": {"type": "PERCENT_OF", "input": "base", "percent": "3"},
            },
            {"base": "100000"},
        )
        source = fx.PerformanceInputTests._settlement(self, "weighted", settlement_amount="100000")
        options = {"settlement_id": source.pk, "note": "按实际时长分配整月共享池"}
        with self.assertRaises(ValidationError):
            review_month(self.room_member, fx.MONTH, **options)
        self.sign("HOURS")
        self.assertEqual(get_performance_item_amounts(self.pay(self.room_member, **options)).net_amount, 3000)

    def test_midmonth_equal_pool_switches_to_confirmed_duration(self):
        role = self.room_member
        stop = fx.MONTH.replace(day=16)
        role.valid_to = stop
        role.save(update_fields=["valid_to"])
        entrant = hire_employee(
            full_name="中途加入", employee_no="MID-FILE", hired_on=stop, assignment=self.assignment
        )
        member = record_project_member(
            project_id=role.project_id,
            project_room_id=role.project_room_id,
            employee_id=entrant.employee_id,
            role_code="HOST",
            valid_from=stop,
        )
        begin = self.start + timedelta(days=14)
        finish = begin + timedelta(minutes=40)
        show = confirm_live_session(
            record_live_session(
                project_room_id=self.room.pk,
                session_key="第二期",
                business_date=begin.date(),
                actual_start_at=begin,
                actual_end_at=finish,
            ).pk
        )
        confirm_live_participant(
            record_live_participant(
                session_id=show.pk,
                member_id=member.pk,
                employee_id=entrant.employee_id,
                role_code="HOST",
                joined_at=begin,
                left_at=finish,
                performance_share="1",
            ).pk
        )
        self.publish(
            {
                "inputs": [{"key": "base", "source": "PROJECT_SETTLEMENT"}],
                "calculation": {"type": "PERCENT_OF", "input": "base", "percent": "3"},
                "distribution": {"mode": "EQUAL"},
            },
            {"base": "100000"},
        )
        source = fx.PerformanceInputTests._settlement(self, "weight-origin", settlement_amount="100000")
        self.sign("HOURS")
        initial = self.pay(role, settlement_id=source.pk, note="结算已确认")
        other = self.pay(member, settlement_id=source.pk, note="结算已确认")
        self.assertEqual([get_performance_item_amounts(i).net_amount for i in (initial, other)], [1800, 1200])
        self.assertEqual(PerformanceItem.objects.count(), 2)

    def test_tied_positions_share_only_the_two_occupied_prizes(self):
        from apps.pm.services.metrics import (
            confirm_metric_capture,
            record_metric_capture,
            record_performance_attribution,
            confirm_performance_attribution,
        )

        _, attribution = fx.PerformanceInputTests._attribution(self)
        job = hire_employee(
            full_name="并列主播", employee_no="TIE02", hired_on=fx.MONTH, assignment=self.assignment
        )
        second = record_project_member(
            project_id=self.room_member.project_id,
            project_room_id=self.room.pk,
            employee_id=job.employee_id,
            role_code="HOST",
            valid_from=fx.MONTH,
        )
        part = confirm_live_participant(
            record_live_participant(
                session_id=self.session.pk,
                member_id=second.pk,
                employee_id=job.employee_id,
                role_code="HOST",
                joined_at=self.start,
                left_at=self.end,
                performance_share="0.4",
            ).pk
        )
        capture = confirm_metric_capture(
            record_metric_capture(
                project_id=self.projects[0].pk,
                session_id=self.session.pk,
                scope_code="PARTICIPANT",
                live_participant_id=part.pk,
                reading_kind_code="INTERVAL",
                coverage_start_at=self.start,
                coverage_end_at=self.end,
                captured_at=self.end + timedelta(minutes=1),
                source_version_key="1",
                source_record_key="tie-gsv",
                gsv="42.123456",
            ).pk
        )
        confirm_performance_attribution(
            record_performance_attribution(
                live_participant_id=part.pk,
                session_metric_id=attribution.session_metric_id,
                attribution_method_code="HOST_SHARE",
                gsv_source_capture_id=capture.pk,
            ).pk
        )
        self.publish(
            {
                "inputs": [{"key": "r", "source": "RANK"}],
                "distribution": {"mode": "INDEPENDENT"},
                "calculation": {
                    "type": "CONDITIONAL",
                    "input": "r",
                    "branches": [
                        {"upper": "1", "inclusive": True, "calculation": {"type": "FIXED", "amount": "600"}},
                        {"upper": "2", "inclusive": True, "calculation": {"type": "FIXED", "amount": "400"}},
                        {"upper": None, "inclusive": False, "calculation": {"type": "FIXED", "amount": "0"}},
                    ],
                },
            },
            {"r": "1"},
        )
        self.sign("RANK")
        self.assertEqual(
            [get_performance_item_amounts(self.pay(m)).net_amount for m in (self.room_member, second)], [500, 500]
        )
