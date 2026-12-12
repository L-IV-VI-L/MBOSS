"""项目角色独立计薪、同池修订、取数权限及数据库事务的回归。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import CommissionRun, CommissionShare, MemberPlan, PerformanceInput, PerformanceItem
from apps.hr.payroll_api import add_commission_sources
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft
from apps.hr.services.employment import hire_employee
from apps.hr.services.monthly_roi_workbench import confirm_member_month
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, payroll_adjustment_amount, payroll_amounts, prepare_payroll, record_tax_feedback,
)
from apps.hr.services.payroll_corrections import record_performance_correction, review_performance_correction
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.performance_results import get_performance_item_amounts, get_performance_item_snapshot
from apps.hr.services.project_pay_review import review_paid_month
from apps.hr.tests import test_performance_inputs as fx
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.pm.models import LiveRoom, ProjectRoom
from apps.pm.services.operations import record_project_member
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog


MONTH = fx.MONTH
END = fx.NEXT_MONTH


def publish(member, percent, mode="INDEPENDENT", source="PROJECT_GSV"):
    """经由正式草稿和发布服务创建可执行规则。"""
    draft = save_draft(project_id=member.project_id, actor_id=None, data={
        "name": "项目验收", "role_code": member.role_code, "effective_month": "2026-11", "sample_inputs": {"base": "100"},
        "configuration": {"inputs": [{"key": "base", "source": source}],
                          "calculation": {"type": "PERCENT_OF", "input": "base", "percent": percent},
                          "distribution": {"mode": mode}},
    })
    return publish_rule(project_id=member.project_id, rule_id=draft.pk, revision=draft.revision, actor_id=None)


def wages(job, amount="5000.00"):
    wage = record_wage_standard(employee_id=job.employee_id, employment_id=job.pk, valid_from=MONTH,
        items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": amount, "attendance_policy_code": "PRORATE"}],
        source_system_code="MANUAL", source_record_key=f"wage-{job.pk}", source_version_key="1")
    confirm_wage_standard(wage.pk)
    return record_attendance_month(employee_id=job.employee_id, employment_id=job.pk, period_month=MONTH,
        source=AttendanceSource("MANUAL", f"attendance-{job.pk}", "1"), unit_code="DAY", required_units="24",
        credited_units="24", confirm=True)


def confirmed(member, **kwargs):
    options = review_month(member, MONTH, **kwargs)
    return review_month(member, MONTH, version=options["version"], **kwargs)


def create_pool(fixture):
    members = [fixture.room_member]
    jobs = [fixture.host]
    for i in range(3):
        job = hire_employee(full_name=f"测试组员{i}", employee_no=f"POOL0{i}", hired_on=MONTH, assignment=fixture.assignment)
        jobs.append(job)
        members.append(record_project_member(project_id=fixture.projects[0].pk, project_room_id=fixture.room.pk,
            employee_id=job.employee_id, role_code="HOST", valid_from=MONTH))
    publish(members[0], "10", "EQUAL", "PROJECT_SETTLEMENT")
    original = fx.PerformanceInputTests._settlement(fixture, "pool-origin", settlement_amount="100000")
    return members, jobs, original


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CommissionMonthTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def test_roster_host_and_room_member_use_one_confirmed_personal_source(self):
        """同一主播可从项目名单或房间核对，最终只保存房间归因对应的一份应发。"""
        project = self.projects[0]
        roster = project.members.create(employee_id=self.host.employee_id, role_code="HOST",
            role_name_snapshot="主播", valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        _, source = fx.PerformanceInputTests._attribution(self)
        rule = publish(self.room_member, "1", source="PERSONAL_GSV")
        admin = User.objects.create_superuser("scope-admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        rights = {"hr.project_plan": "view review_month", "hr.commission_scheme": "view", "hr.scheme_choice": "view",
                  "pm.project": "view", "pm.project_room": "view", "pm.member": "view", "pm.attribution": "view"}
        rules = "/api/hr/custom-commission-rules/"
        choices = f"{rules}{rule.pk}/review-members/"
        review = "/api/hr/custom-commission/month-review/"
        query = {"project_id": project.pk, "period_month": "2026-11"}
        selected = {"member_id": self.room_member.pk, "period_month": "2026-11", "expected_rule_id": rule.pk}
        direct = {"member_id": roster.pk, "period_month": "2026-11"}
        for index, limited in enumerate(({"pm.attribution": ("id",)}, {"pm.project_room": ("id",)},
                                         {"pm.project": ("id", "name")}, {})):
            actor = create_operator(admin=admin, catalog=catalog, username=f"scope-{index}", password=PASSWORD,
                department=project.department, department_ids=(project.department_id,), rights=rights, menus=(),
                read_fields=limited)
            client = Client(enforce_csrf_checks=True)
            sign_in(client, actor.username)
            row, = client.get(rules, query).json()["results"]
            self.assertEqual(row["can_review_month"], not limited, limited)
            candidates = client.get(choices, query | {"role_code": "HOST"})
            if limited:
                self.assertEqual(candidates.status_code, 403)
                self.assertEqual(submit(client, review, selected).status_code, 403)
                self.assertEqual(submit(client, review, direct).status_code, 403)
                room = {"member_id": self.room_member.pk, "period_month": "2026-11"}
                self.assertEqual(submit(client, review, room).status_code, 403)
                continue
            self.assertEqual(candidates.status_code, 200, candidates.content)
            self.assertEqual([r["id"] for r in candidates.json()["members"]], [self.room_member.pk])
            preview = submit(client, review, selected)
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertEqual(preview.json()["amount"], "0.42")
            self.assertEqual(preview.json()["evidence"]["attributions"], [source.pk])
            self.assertEqual(submit(client, review, direct).json()["version"], preview.json()["version"])
            for data in (selected, direct):
                self.assertEqual(submit(client, review, data | {"version": preview.json()["version"]}).status_code, 204)
        self.assertEqual(PerformanceInput.objects.get().member_id, self.room_member.pk)
        self.assertEqual(PerformanceItem.objects.count(), 1)

    def test_roster_host_cannot_replace_missing_or_partial_room_membership(self):
        """整月的项目名单不能补足缺失的房间或月中才生效的成员关系。"""
        project = self.projects[1]
        roster = project.members.create(employee_id=self.host.employee_id, role_code="HOST",
            role_name_snapshot="主播", valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        publish(roster, "1", source="PERSONAL_GSV")
        with self.assertRaisesMessage(ValidationError, "直播间成员关系"):
            review_month(roster, MONTH)
        room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code="13", name="月中加入"),
            valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        record_project_member(project_id=project.pk, project_room_id=room.pk, employee_id=self.host.employee_id,
                              role_code="HOST", valid_from=MONTH + timedelta(days=1))
        with self.assertRaisesMessage(ValidationError, "整月参与资格"):
            review_month(roster, MONTH)
        self.assertFalse(CommissionRun.objects.exists())

    def test_two_real_rooms_still_require_personal_reconciliation(self):
        """第二个真实房间不能用任意一间的归因代替。"""
        room = ProjectRoom.objects.create(project=self.projects[0], room=LiveRoom.objects.create(room_code="12", name="另一间"),
            valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        record_project_member(project_id=room.project_id, project_room_id=room.pk, employee_id=self.host.employee_id,
                              role_code="HOST", valid_from=MONTH)
        publish(self.room_member, "1", source="PERSONAL_GSV")
        with self.assertRaisesMessage(ValidationError, "多个直播间"):
            review_month(self.room_member, MONTH)
        self.assertFalse(CommissionRun.objects.exists())

    def test_cross_project_roles_pay_7400_and_reject_competing_old_entry(self):
        host = self.room_member
        room = ProjectRoom.objects.create(project=self.projects[1], room=LiveRoom.objects.create(room_code="11", name="乙间"),
            valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        operator = record_project_member(project_id=room.project_id, project_room_id=room.pk,
                              employee_id=self.host.employee_id, role_code="OPERATOR", valid_from=MONTH)
        for member, metric, amount, rate in ((host, self.metrics[0], "100000", "1"), (operator, self.metrics[1], "70000", "2")):
            metric.final_gsv = Decimal(amount)
            metric.save(update_fields=["final_gsv"])
            publish(member, rate)
        first, second = confirmed(host), confirmed(operator)
        self.assertEqual([get_performance_item_amounts(i).net_amount for i in (first, second)],
                         [Decimal("1000"), Decimal("1400")])
        batch = create_payroll_batch(batch_code="ROLE-TWO", period_month=MONTH, business_period_start=MONTH, business_period_end=END)
        draft = prepare_payroll(batch_id=batch.pk, employment_id=self.host.pk, attendance_id=wages(self.host).pk,
            performance_ids=[first.pk, second.pk], performance_merge_basis="分别按甲乙项目不同角色计提")
        self.assertEqual(payroll_amounts(confirm_payroll_gross(draft.pk))["gross_amount"], "7400.00")
        self.assertEqual(confirmed(host).pk, first.pk)
        self.assertEqual(PerformanceItem.objects.count(), 2)
        old = review_paid_month(first.member_plan, host, MONTH)
        with self.assertRaises(ValidationError):
            review_paid_month(first.member_plan, host, MONTH, version=old["version"], reason="尝试重复取数")
        self.assertEqual(PerformanceInput.objects.count(), 2)

    def test_old_confirmed_source_prevents_another_entry_and_extra_room_does_not_duplicate(self):
        # 从旧入口计提过的项目须先对账，不能靠换输入编号进入新方案。
        old = fx.PerformanceInputTests._binding(self, "project_gsv")
        fx.PerformanceInputTests._record(self, old, monthly_metric_id=self.metrics[0].pk, confirm=True)
        publish(self.room_member, "1")
        with self.assertRaisesMessage(ValidationError, "已有其他绩效输入"):
            review_month(self.room_member, MONTH)
        self.assertFalse(CommissionRun.objects.exists())
        # 在另一项目的两个直播间做同一角色，整体项目数据只产生一份个人应发。
        project = self.projects[1]
        members = []
        for i in range(2):
            room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code=f"EX{i}", name=f"测试{i}"),
                valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
            members.append(record_project_member(project_id=project.pk, project_room_id=room.pk,
                employee_id=self.host.employee_id, role_code="HOST", valid_from=MONTH))
        publish(members[0], "2")
        item = confirmed(members[1])
        self.assertEqual(confirmed(members[0]).pk, item.pk)
        with self.assertRaisesMessage(ValidationError, "不适用于"):
            confirm_member_month(members[0], MONTH, self.host.pk, item.member_plan_id, "x" * 64, "", None)
        self.assertEqual(PerformanceItem.objects.count(), 1)

    def test_pool_frozen_source_replay_revision_and_four_payroll_deltas(self):
        members, jobs, receipt = create_pool(self)
        options = dict(settlement_id=receipt.pk, note="项目十一月整月确认结款")
        preview = review_month(members[1], MONTH, **options)
        self.assertEqual(preview["amount"], "2500.00")
        self.assertFalse(MemberPlan.objects.exists())
        self.assertFalse(PerformanceInput.objects.exists())
        for member in members[:2]:
            review_month(member, MONTH, version=preview["version"], **options)
        self.assertEqual((CommissionRun.objects.count(), CommissionShare.objects.count()), (1, 4))
        self.assertEqual(sorted(get_performance_item_amounts(i).net_amount for i in PerformanceItem.objects.all()),
                         [Decimal("2500")] * 4)
        batch = create_payroll_batch(batch_code="POOL-WAGE", period_month=MONTH, business_period_start=MONTH, business_period_end=END)
        lines = []
        for job in jobs:
            item = PerformanceItem.objects.get(employment=job)
            gross = confirm_payroll_gross(prepare_payroll(batch_id=batch.pk, employment_id=job.pk,
                attendance_id=wages(job).pk, performance_ids=[item.pk]).pk)
            social = confirm_social_input(record_social_input(employee_id=job.employee_id, period_month=MONTH,
                source_system_code="FINANCE", source_record_key=f"s-{job.pk}", source_version_key="1", personal_amount="0").pk)
            tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="0",
                                      source=FeedbackSource("FINANCE", f"t-{job.pk}", "1"))
            net = confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=social.pk,
                                      personal_social_amount="0", social_allocation_note="已核对")
            lines.append(net.lines.get(line_code="PERFORMANCE"))
        close_payroll_batch(batch.pk)
        revised = fx.PerformanceInputTests._settlement(self, "pool-origin", settlement_amount="120000",
            source_version_key="v2", supersedes_id=receipt.pk, correction_reason="结款增加")
        options.update(settlement_id=revised.pk)
        updated = confirmed(members[0], reason="据更正结款核差", **options)
        self.assertEqual(get_performance_item_snapshot(updated)["commission_allocation"]["share"], "3000.00")
        for line in lines:
            review = review_performance_correction(line.pk)
            self.assertEqual(review.delta, Decimal("500.00"))
            adjustment = record_performance_correction(original_line_id=line.pk, revised_item_id=review.revised.pk,
                period_month=END, reason="结款更正后的个人差额")
            self.assertEqual(payroll_adjustment_amount(adjustment), "500.00")
        self.assertEqual((CommissionRun.objects.count(), CommissionShare.objects.count()), (2, 8))

    def test_rollback_all_recipients_and_reject_foreign_source(self):
        members, _, receipt = create_pool(self)
        wrong = fx.PerformanceInputTests._settlement(self, "other-brand", project_id=self.projects[1].pk)
        with self.assertRaises(ValidationError):
            review_month(members[0], MONTH, wrong.pk, "串用原单")
        token = review_month(members[0], MONTH, receipt.pk, "整月")["version"]
        with patch("apps.hr.services.custom_commission_month.confirm_performance_result", side_effect=RuntimeError("中断")):
            with self.assertRaises(RuntimeError):
                review_month(members[0], MONTH, receipt.pk, "整月", version=token)
        self.assertFalse(CommissionRun.objects.exists())
        self.assertFalse(PerformanceInput.objects.exists())
        review_month(members[0], MONTH, receipt.pk, "整月", version=token)
        self.assertEqual(CommissionShare.objects.count(), 4)

    def test_review_requires_source_plain_fields_as_well_as_project_and_rule(self):
        admin = User.objects.create_superuser("commission-admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        rule = publish(self.room_member, "1")
        client = Client(enforce_csrf_checks=True)
        data = {"member_id": self.room_member.pk, "period_month": "2026-11"}
        url = "/api/hr/custom-commission/month-review/"
        rights = {"hr.project_plan": "view review_month", "hr.commission_scheme": "view",
                  "hr.scheme_choice": "view", "pm.project": "view", "pm.project_room": "view", "pm.member": "view", "pm.month_metric": "view"}
        dept = self.projects[0].department
        rules_api = "/api/hr/custom-commission-rules/"
        member_api = f"{rules_api}{rule.pk}/review-members/"
        project_month = {"project_id": self.projects[0].pk, "period_month": "2026-11"}
        selection = project_month | {"role_code": "HOST"}
        for name, limited, status in (("without-source", {"pm.month_metric": {"id"}}, 403), ("with-source", {}, 200)):
            actor = create_operator(admin=admin, catalog=catalog, username=name, password=PASSWORD, department=dept,
                department_ids=(dept.pk,), rights=rights, menus={"hr.project_plan"}, read_fields=limited)
            sign_in(client, actor.username)
            page = client.get(rules_api, project_month)
            self.assertEqual(page.status_code, 200, page.content)
            current, = page.json()["results"]
            self.assertEqual((current["month_status"], current["can_review_month"]), ("CURRENT", status == 200))
            choices = client.get(member_api, selection)
            self.assertEqual(choices.status_code, status, choices.content)
            if status == 200:
                self.assertEqual(choices.json()["members"], [
                    {"id": self.room_member.pk, "employee_id": self.room_member.employee_id, "employee_name": None}])
                for changed in ({"role_code": "MANAGER"}, {"period_month": "2026-10"}, {"project_id": self.projects[1].pk}):
                    self.assertEqual(client.get(member_api, selection | changed).status_code, 403)
                self.assertEqual(client.get(url, data | {"expected_rule_id": rule.pk}).status_code, 200)
                self.assertEqual(submit(client, url, data | {"expected_rule_id": rule.pk + 1}).status_code, 400)
                self.assertEqual(submit(client, url, data | {"expected_rule_id": rule.pk}).status_code, 200)
            else:
                self.assertEqual(client.get(url, data | {"expected_rule_id": rule.pk}).status_code, 403)
            response = submit(client, url, data)
            self.assertEqual(response.status_code, status, response.content)
            if status == 200:
                self.assertEqual(response.json()["amount"], "1.00")
                self.assertTrue(AuditLog.objects.filter(actor=actor, resource_code="hr.project_plan", action="policy.read",
                    detail__operation="commission.month.preview", target_id=str(self.room_member.pk)).exists())
                self.assertEqual(submit(client, url, data | {"version": response.json()["version"]}).status_code, 204)
        item = PerformanceItem.objects.get()
        readable = [{"performance_item_id": item.pk}]
        add_commission_sources(for_user(actor), readable)
        self.assertEqual(readable, [{"performance_item_id": item.pk, "commission_project": self.projects[0].name,
                        "role_code": "HOST", "commission_rule": "项目验收", "plan_version_id": item.plan_version_id}])
        restricted = create_operator(admin=admin, catalog=catalog, username="without-scheme", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={k: v for k, v in rights.items() if k != "hr.commission_scheme"},
            menus={"hr.project_plan"})
        hidden = [{"performance_item_id": item.pk}]
        add_commission_sources(for_user(restricted), hidden)
        self.assertEqual(hidden, [{"performance_item_id": item.pk}])
        self.assertEqual(PerformanceItem.objects.count(), 1)

    def test_review_entry_uses_original_source_scope_and_full_pool_members(self):
        project = self.projects[0]
        rule = publish(self.room_member, "1", "EQUAL")
        current_department = Department.objects.create(code="new-team", name="调整后部门")
        project.department = current_department
        project.save(update_fields=["department"])
        admin = User.objects.create_superuser("entry-admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        rights = {"hr.project_plan": "view review_month", "hr.commission_scheme": "view", "hr.scheme_choice": "view",
                  "pm.project": "view", "pm.project_room": "view", "pm.member": "view", "pm.month_metric": "view"}
        actor = create_operator(admin=admin, catalog=catalog, username="new-team-reviewer", password=PASSWORD,
            department=current_department, department_ids=(current_department.pk,), rights=rights, menus=())
        client = Client(enforce_csrf_checks=True)
        sign_in(client, actor.username)
        url = f"/api/hr/custom-commission-rules/{rule.pk}/review-members/"
        query = {"project_id": project.pk, "period_month": "2026-11", "role_code": "HOST"}
        # 11 月的真实月报仍归原部门，12 月的来源尚待登记，可先进入核对。
        self.assertEqual(client.get(url, query).status_code, 403)
        query["period_month"] = "2026-12"
        self.assertEqual(client.get(url, query).status_code, 200)
        record_project_member(project_id=project.pk, project_room_id=self.room.pk, employee_id=self.manager.employee_id,
                              role_code="HOST", valid_from=END + timedelta(days=1))
        self.assertEqual(client.get(url, query).status_code, 403)

    def test_personal_gsv_picker_and_settlement_picker_use_their_own_source_rights(self):
        project = self.projects[0]
        personal = publish(self.room_member, "1", source="PERSONAL_GSV")
        management = publish(self.managed_members[0], "1", source="PROJECT_SETTLEMENT")
        fx.PerformanceInputTests._settlement(self, "navigation-income", settlement_amount="12000")
        admin = User.objects.create_superuser("source-admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        rights = {"hr.project_plan": "view review_month", "hr.commission_scheme": "view", "hr.scheme_choice": "view",
                  "pm.project": "view", "pm.project_room": "view", "pm.member": "view", "pm.attribution": "view",
                  "finance.income": "view"}
        client = Client(enforce_csrf_checks=True)
        query = {"project_id": project.pk, "period_month": "2026-11"}
        for limited in (False, True):
            actor = create_operator(admin=admin, catalog=catalog, username=f"entry-source-{int(limited)}", password=PASSWORD,
                department=project.department, department_ids=(project.department_id,), rights=rights, menus=(),
                read_fields={"finance.income": ("id",)} if limited else {})
            sign_in(client, actor.username)
            url = "/api/hr/custom-commission-rules/"
            page = client.get(url, query)
            self.assertEqual(page.status_code, 200, page.content)
            self.assertEqual({row["id"]: row["can_review_month"] for row in page.json()["results"]},
                             {personal.pk: True, management.pk: not limited})
            selected = client.get(f"{url}{personal.pk}/review-members/", query | {"role_code": "HOST"})
            self.assertEqual(selected.status_code, 200, selected.content)
            self.assertEqual([row["id"] for row in selected.json()["members"]], [self.room_member.pk])


class ConcurrentCommissionTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_parallel_pool_confirmation_creates_one_pool_and_four_shares(self):
        fx.PerformanceInputTests.setUpTestData.__func__(type(self))
        members, _, receipt = create_pool(self)
        token = review_month(members[0], MONTH, receipt.pk, "整月")["version"]
        barrier = Barrier(2)

        def worker(index):
            try:
                barrier.wait(timeout=10)
                return review_month(members[index], MONTH, receipt.pk, "整月", version=token).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(len(set(executor.map(worker, [0, 1]))), 2)
        self.assertEqual((CommissionRun.objects.count(), CommissionShare.objects.count(), PerformanceItem.objects.count()), (1, 4, 4))
