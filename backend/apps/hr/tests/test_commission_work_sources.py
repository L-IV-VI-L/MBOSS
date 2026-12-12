"""验证项目底薪名单、顶班计时、等号选档和工资采用前的来源复核。"""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.hr.services import commission_work_sources as work
from apps.hr.services.commission_formula import CommissionFormula
from apps.hr.services.cooperation_templates import cooperation_templates
from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft
from apps.hr.services.performance_inputs import assert_performance_input_sources_current
from apps.hr.tests import test_performance_inputs as fx
from apps.hr.tests.test_custom_commission_month import wages
from apps.pm.services.operations import record_project_member


class WorkSourceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def test_only_normal_participation_does_not_earn_substitute_pay(self):
        amounts, refs = work.collect(work.DUTY_SECONDS, self.room_member, self.host.pk, fx.MONTH, fx.NEXT_MONTH, None)
        self.assertEqual(amounts, {work.SUB: Decimal(0), work.REGULAR: Decimal(3600)})
        self.assertEqual(refs[work.REGULAR]["participant_ids"], [self.participant.pk])
        self.assertEqual(refs[work.SUB]["participant_ids"], [])

    def test_salary_selection_snapshot_ignores_duplicate_roles_and_rechecks_roster(self):
        wages(self.host, "5000")
        wages(self.manager, "7000")
        pr = self.projects[0]
        record_project_member(project_id=pr.pk, project_room_id=self.room.pk, employee_id=self.host.employee_id,
                              role_code="OPERATOR", valid_from=fx.MONTH)
        cfg = {"inputs":[{"key":"base","source":"PROJECT_BASE_SALARY"}],
               "calculation":{"type":"PERCENT_OF","input":"base","percent":"1"},
               "distribution":{"mode":"INDEPENDENT"}}
        manager = self.managed_members[0]
        draft = save_draft(project_id=pr.pk, actor_id=None, data={"name":"底薪测试","effective_month":"2026-11",
            "role_code":"MANAGER","configuration":cfg,"sample_inputs":{"base":"10000"}})
        publish_rule(project_id=pr.pk, rule_id=draft.pk, revision=draft.revision, actor_id=None)
        default = review_month(manager, fx.MONTH)
        self.assertEqual(default["amount"], "50.00")
        custom = review_month(manager, fx.MONTH, salary_selection=[self.manager.employee_id])
        self.assertEqual(custom["amount"], "70.00")
        for invalid in ([], [self.host.employee_id, self.host.employee_id], [999999]):
            with self.assertRaises(ValidationError):
                review_month(manager, fx.MONTH, salary_selection=invalid)
        confirmed = review_month(manager, fx.MONTH, version=default["version"])
        # 同月下半月加入的场控采用半月底薪，原默认名单需要重新确认。
        record_project_member(project_id=pr.pk, project_room_id=self.room.pk, employee_id=self.manager.employee_id,
                              role_code="CONTROL", valid_from=fx.MONTH+timedelta(days=15))
        with self.assertRaises(ValidationError):
            assert_performance_input_sources_current(confirmed.performance_input_id)
        self.assertEqual(review_month(manager,fx.MONTH)["amount"],"85.00")

    def test_both_exact_salary_thresholds_follow_the_selected_upper_bound(self):
        scheme = next(t for t in cooperation_templates() if t["code"] == "salary-manager")
        cfg, samples = scheme["configuration"], scheme["sample_inputs"]
        # 模拟整月结款等于目标。切换等号时仅发生边界名次变更。
        samples.update(settled="10000", target="10000")
        for idx, value, current, following in [(0,"1.3","0.00","150.00"), (1,"1.6","150.00","300.00")]:
            samples["multiple"] = value
            for inclusive, expected in [(True, current), (False, following)]:
                cfg["calculation"]["branches"][idx]["inclusive"] = inclusive
                self.assertEqual(CommissionFormula(cfg,publish=True).trial(samples)["amount"], expected)

    def test_mixed_host_retains_normal_commission_and_separate_actual_hours(self):
        cfg = next(t["configuration"] for t in cooperation_templates() if t["code"] == "host-and-substitute")
        for regular, hours, expected in [("2","0","1000.00"),("0","1.5","150.00"),("2","1.5","1150.00")]:
            self.assertEqual(CommissionFormula(cfg,publish=True).trial({
                "settled":"10000","regular":regular,"hours":hours})["amount"],expected)
