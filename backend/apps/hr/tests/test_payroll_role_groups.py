"""校验方案角色组合的工资采用、重验和历史防重。"""

import re
from base64 import b64encode
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Assignment, MemberPlan, PayrollBatch, RecordStatus
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (
    FeedbackSource, close_payroll_batch, confirm_payroll_adjustment, confirm_payroll_gross, confirm_payroll_net,
    create_payroll_batch, payroll_amounts, payroll_role_group_snapshot, prepare_payroll, preview_payroll_role_groups,
    record_tax_feedback,
)
from apps.hr.services.payroll_corrections import review_performance_correction
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.hr.services.payroll_role_groups import RoleGroupError
from apps.hr.services.payroll_role_group_corrections import (
    list_role_group_correction_lines, record_role_group_correction, review_role_group_correction,
    role_group_correction_snapshot,
)
from apps.hr.services.performance import confirm_member_plan, create_plan, create_plan_version
from apps.hr.services.performance_inputs import record_performance_input
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric, record_project_member


@override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test-v1", MBOSS_PAYROLL_KEYS={"test-v1": b64encode(b"p" * 32).decode()})
class PayrollRoleGroupTests(TestCase):
    month = date(2026, 11, 1)
    end = date(2026, 12, 1)

    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="OPS", name="直播运营")
        cls.job = hire_employee(full_name="角色组样例", employee_no="GROUP01", hired_on=cls.month,
                                assignment=AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR))
        client = Client.objects.create(client_code="C2026110001", code_month=cls.month, sequence_no=1, name="样例客户",
                                      create_request_key="roles-client", create_request_fingerprint="a" * 64)
        project = Project.objects.create(client=client, department=department, starts_on=cls.month,
                                         project_code="P2026110001", code_month=cls.month, sequence_no=1, name="样例品牌",
                                         create_request_key="roles-project", create_request_fingerprint="b" * 64)
        cls.project_version = ProjectVersion.objects.create(
            project=project, revision_no=1, effective_from_at=datetime.combine(cls.month, time.min, tzinfo=timezone.get_default_timezone()),
            department=department, department_name_snapshot=department.name, project_name_snapshot=project.name,
            project_status_code=Project.Status.ONGOING, recorded_at=timezone.now(),
        )
        room = LiveRoom.objects.create(room_code="1", name="样例直播间")
        cls.room = ProjectRoom.objects.create(project=project, room=room, valid_from=cls.month,
                                              status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now())
        cls.members = {
            role: record_project_member(project_id=project.pk, project_room_id=cls.room.pk, employee_id=cls.job.employee_id,
                                        role_code=role, valid_from=cls.month)
            for role in ("HOST", "CONTROL")
        }
        cls.attendance = record_attendance_month(
            employee_id=cls.job.employee_id, employment_id=cls.job.pk, period_month=cls.month,
            source=AttendanceSource("MANUAL", "roles-attendance", "1"), unit_code="DAY",
            required_units="24", credited_units="24", confirm=True,
        )
        confirm_wage_standard(record_wage_standard(
            employee_id=cls.job.employee_id, employment_id=cls.job.pk, valid_from=cls.month,
            source_system_code="MANUAL", source_record_key="roles-wage", source_version_key="1",
            items=[{"item_code": "BASIC", "item_name_snapshot": "基本工资", "amount": "5000", "attendance_policy_code": "PRORATE"}],
        ).pk)
        cls.social = confirm_social_input(record_social_input(
            employee_id=cls.job.employee_id, period_month=cls.month, source_system_code="FINANCE",
            source_record_key="roles-social", source_version_key="1", personal_amount="0",
        ).pk)

    def _batch(self, code, **fields):
        return create_payroll_batch(batch_code=code, period_month=self.month, business_period_start=self.month,
                                    business_period_end=self.end, **fields)

    def _policy(self, mode="MUTEX"):
        return {"policy_code": "ROLE_SET", "policy_revision": 1, "project_room_id": self.room.pk,
                "mode": mode, "role_codes": ["CONTROL", "HOST"]}

    def _group(self, policy):
        return {**policy, "business_period_start": self.month.isoformat(), "business_period_end": self.end.isoformat(),
                "basis": "采用双方已确认的方案角色顺序"}

    def _result(self, role, amount, policy, *, prior=None, metric=None):
        plan_id = prior.plan_version.plan_id if prior else create_plan(plan_code=f"plan_{role}", name=f"{role}绩效").pk
        expression = {"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": amount}
        inputs, sample = [], {}
        if metric is not None:
            inputs = [{"code": "project_gsv", "value_type": "DECIMAL", "unit_code": "CNY"}]
            sample = {"project_gsv": amount}
            expression = {"kind": "input", "code": "project_gsv"}
        version = create_plan_version(
            plan_id=plan_id, valid_from=self.month, input_schema=inputs, parameter_values=[], role_merge_policy=policy,
            expression=expression,
        )
        binding = confirm_member_plan(
            version_id=version.pk, scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk, role_code=role,
            valid_from=self.month, samples=[{"inputs": sample, "expected": amount}],
            supersedes_id=prior.member_plan_id if prior else None, change_reason="角色金额已更正" if prior else None,
        )
        record = record_performance_input(
            employee_id=self.job.employee_id, input_key=f"input-{role}", period_month=self.month,
            employment_id=self.job.pk, member_id=self.members[role].pk, member_plan_id=binding.pk, plan_version_id=version.pk,
            business_period_start=self.month, business_period_end=self.end, source_system_code="MANUAL",
            source_record_key=f"input-{role}", source_version_key=str(prior.revision_no + 1) if prior else "1",
            supersedes_id=prior.performance_input_id if prior else None, correction_reason="角色金额已更正" if prior else None,
            confirm=True, monthly_metric_id=metric.pk if metric else None,
        )
        return confirm_performance_result(calculate_performance_result(
            performance_input_id=record.pk, supersedes_id=prior.pk if prior else None,
            correction_reason="采用新版绩效输入" if prior else None,
        ).pk)

    def _prepare(self, batch, **values):
        return prepare_payroll(batch_id=batch.pk, employment_id=self.job.pk, attendance_id=self.attendance.pk, **values)

    def _confirm_net(self, gross):
        tax = record_tax_feedback(payroll_id=gross.pk, gross_fingerprint=gross.gross_fingerprint, tax_amount="0",
                                  source=FeedbackSource("FINANCE", f"roles-tax-{gross.pk}", "1"))
        return confirm_payroll_net(gross.pk, tax_input_id=tax.pk, social_input_id=self.social.pk,
                                   personal_social_amount="0", social_allocation_note="账单已确认零分额")

    def _original_group_payroll(self):
        policy = {**self._policy(), "role_codes": ["HOST", "CONTROL"]}
        host = self._result("HOST", "60", policy)
        control = self._result("CONTROL", "30", policy)
        batch = self._batch("GROUP_DELTA_ORIGIN")
        trial = self._prepare(batch, performance_role_groups=[self._group(policy)])
        payroll = self._confirm_net(confirm_payroll_gross(trial.pk))
        close_payroll_batch(batch.pk)
        return payroll.lines.get(line_code="PERFORMANCE"), policy, host, control

    def _record_group_delta(self, review, *, replace_pending_id=None):
        return record_role_group_correction(
            original_line_id=review.line.pk, period_month=self.month, reason="复核整组当前采用版本",
            preview_token=review.preview_token, replace_pending_id=replace_pending_id,
        )

    def test_mutex_uses_frozen_priority_blocks_manual_and_cross_batch_reuse(self):
        policy = self._policy()
        control = self._result("CONTROL", "20", policy)
        host = self._result("HOST", "60", policy)
        group = self._group(policy)
        batch = self._batch("ROLE_ORIGIN")
        with self.assertRaisesMessage(RoleGroupError, "须按完整角色组"):
            self._prepare(batch, performance_ids=[host.pk])
        check = preview_payroll_role_groups(batch_id=batch.pk, employment_id=self.job.pk, performance_role_groups=[group])
        preview, = check["items"]
        self.assertEqual([(row["id"], row["selected"]) for row in preview["candidates"]], [(control.pk, True), (host.pk, False)])
        self.assertEqual(preview["adopted_amount"], "20.00")
        trial = self._prepare(batch, performance_role_groups=[group], performance_role_group_preview_token=check["preview_token"])
        self.assertEqual(payroll_amounts(trial)["gross_amount"], "5020.00")
        self.assertEqual(trial.lines.get(line_code="PERFORMANCE").performance_item_id, control.pk)
        frozen = self._confirm_net(confirm_payroll_gross(trial.pk))
        line = frozen.lines.get(line_code="PERFORMANCE")
        with self.assertRaisesMessage(RoleGroupError, "须按整组核对差额"):
            review_performance_correction(line.pk)
        self.assertEqual(payroll_role_group_snapshot(frozen), [preview])
        self._batch("ROLE_ORIGIN", supersedes_id=batch.pk, change_reason="草稿不撤销原采用")
        with self.assertRaisesMessage(RoleGroupError, "已在其他工资批次确认"):
            self._prepare(self._batch("ROLE_OTHER"), performance_role_groups=[group])
        new_manual = self._result("HOST", "62", None, prior=host)
        with self.assertRaisesMessage(RoleGroupError, "已在其他工资批次确认"):
            self._prepare(self._batch("ROLE_MANUAL_OTHER"), performance_ids=[new_manual.pk])
        self.assertEqual(confirm_payroll_gross(frozen.pk).gross_fingerprint, frozen.gross_fingerprint)
        self.assertEqual(self._prepare(batch, performance_role_groups=[group]).pk, frozen.pk)

    def test_add_resolves_each_role_and_preserves_both_source_lines(self):
        policy = self._policy("ADD")
        control = self._result("CONTROL", "20", policy)
        host = self._result("HOST", "60", policy)
        row = confirm_payroll_gross(self._prepare(self._batch("ROLE_ADD"), performance_role_groups=[self._group(policy)]).pk)
        lines = list(row.lines.filter(line_code="PERFORMANCE"))
        self.assertEqual(payroll_amounts(row)["gross_amount"], "5080.00")
        self.assertEqual({line.performance_item_id for line in lines}, {control.pk, host.pk})
        self.assertEqual(len({line.source_snapshot["role_group"]["group_key"] for line in lines}), 1)
        self.assertNotIn("amount", lines[0].source_snapshot["role_group"])

    def test_missing_conflicting_policy_and_ambiguous_candidates_fail_closed(self):
        policy = self._policy()
        host = self._result("HOST", "60", policy)
        batch = self._batch("ROLE_INCOMPLETE")
        selections = {"batch_id": batch.pk, "employment_id": self.job.pk, "performance_role_groups": [self._group(policy)]}
        with self.assertRaisesMessage(RoleGroupError, "缺少当前可采用"):
            preview_payroll_role_groups(**selections)
        control = self._result("CONTROL", "20", {**policy, "policy_revision": 2})
        with self.assertRaisesMessage(RoleGroupError, "方案角色组合不一致"):
            preview_payroll_role_groups(**selections)
        with patch("apps.hr.services.payroll_role_groups._current_candidates", return_value=[host, control, host]):
            with self.assertRaisesMessage(RoleGroupError, "同一角色有多份"):
                preview_payroll_role_groups(**selections)
        self.assertFalse(batch.records.exists())

    def test_revised_excluded_role_requires_retrial_and_preview_exposes_frozen_context(self):
        policy = self._policy()
        self._result("CONTROL", "20", policy)
        host = self._result("HOST", "60", policy)
        group = self._group(policy)
        batch = self._batch("ROLE_RETRIAL")
        row = self._prepare(batch, performance_role_groups=[group])
        self._result("HOST", "70", policy, prior=host)
        with self.assertRaisesMessage(RoleGroupError, "候选绩效已有变化"):
            self._prepare(batch, performance_role_groups=[group])
        with self.assertRaisesMessage(RoleGroupError, "候选绩效已有变化"):
            confirm_payroll_gross(row.pk)
        row.refresh_from_db()
        self.assertIsNone(row.gross_confirmed_at)
        self.assertEqual(payroll_role_group_snapshot(row)[0]["candidates"][1]["amount"], "60.00")
        preview_url = "/api/preview/payroll/performance-role-groups/"
        settings_url = "apps.pm.tests.payroll_preview_urls"
        with override_settings(ROOT_URLCONF=settings_url, MBOSS_BUSINESS_PREVIEW=True), patch(
            "apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(settings.DATABASES["default"]["NAME"])),
        ):
            response = self.client.post(preview_url, {"batch_id": batch.pk, "employment_id": self.job.pk,
                                                      "performance_role_groups": [group]}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["candidates"][1]["amount"], "70.00")

    def test_http_adoption_requires_fresh_preview_token_for_complete_candidates(self):
        policy = self._policy()
        self._result("CONTROL", "20", policy)
        host = self._result("HOST", "60", policy)
        batch = self._batch("ROLE_TOKEN")
        group = self._group(policy)
        root_url = "/api/preview/payroll/"
        selection = {"batch_id": batch.pk, "employment_id": self.job.pk, "performance_role_groups": [group]}
        submission = {**selection, "attendance_id": self.attendance.pk, "performance_ids": [], "adjustment_ids": []}
        with override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True), patch(
            "apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(settings.DATABASES["default"]["NAME"])),
        ):
            missing = self.client.post(f"{root_url}prepare/", submission, content_type="application/json")
            self.assertEqual(missing.json()["role_group_validation"], "role_group_preview_required")
            token = self.client.post(f"{root_url}performance-role-groups/", selection,
                                     content_type="application/json").json()["preview_token"]
            self._result("HOST", "65", policy, prior=host)
            outdated = self.client.post(f"{root_url}prepare/", {**submission, "performance_role_group_preview_token": token},
                                        content_type="application/json")
            self.assertEqual(outdated.json()["role_group_validation"], "role_group_changed")
            self.assertFalse(batch.records.exists())
            current = self.client.post(f"{root_url}performance-role-groups/", selection, content_type="application/json").json()
            saved = self.client.post(f"{root_url}prepare/", {**submission, "performance_role_group_preview_token": current["preview_token"]},
                                     content_type="application/json")
            self.assertEqual(saved.status_code, 201)
            details = self.client.get(f"{root_url}{saved.json()['id']}/").json()
        self.assertEqual(details["performance_role_groups"], current["items"])

    def test_confirmed_month_source_replacement_blocks_group_even_if_only_excluded_role_uses_it(self):
        source = {"project_id": self.room.project_id, "project_version_id": self.project_version.pk, "period_month": self.month,
                  "source_system_code": "PM", "source_record_key": "role-source", "source_line_key": "ROOT",
                  "live_duration_seconds": 3600, "input_manifest": {}, "final_gsv": "60", "gsv_confirmation_note": "已核对"}
        metric = confirm_monthly_metric(record_monthly_metric(**source, source_version_key="1").pk)
        policy = self._policy()
        self._result("CONTROL", "20", policy)
        self._result("HOST", "60", policy, metric=metric)
        batch = self._batch("ROLE_PM_REVISION")
        group = self._group(policy)
        payroll = self._prepare(batch, performance_role_groups=[group])
        later = record_monthly_metric(**source, source_version_key="2")
        self.assertEqual(self._prepare(batch, performance_role_groups=[group]).pk, payroll.pk)
        confirm_monthly_metric(later.pk)
        with self.assertRaisesMessage(RoleGroupError, "缺少当前可采用"):
            confirm_payroll_gross(payroll.pk)
        payroll.refresh_from_db()
        self.assertIsNone(payroll.gross_confirmed_at)
        self.assertEqual(payroll_amounts(payroll)["gross_amount"], "5020.00")

    def test_role_group_delta_adopts_joint_policy_revision_and_reuses_closed_baseline(self):
        line, old_policy, host, control = self._original_group_payroll()
        first = review_role_group_correction(line.pk)
        self.assertEqual(first.delta, 0)
        self.assertFalse(first.can_submit)
        self.assertEqual(list(list_role_group_correction_lines(self.month)), [line])
        policy = {**old_policy, "policy_revision": 2, "role_codes": ["CONTROL", "HOST"]}
        control = self._result("CONTROL", "90", policy, prior=control)
        with self.assertRaisesMessage(RoleGroupError, "方案角色组合不一致"):
            review_role_group_correction(line.pk)
        self._result("HOST", "60", policy, prior=host)
        review = review_role_group_correction(line.pk)
        self.assertEqual((review.original_amount, review.baseline_amount, review.revised_amount, review.delta),
                         (Decimal("60"), Decimal("60"), Decimal("90"), Decimal("30")))
        self.assertEqual(review.current["candidates"][0]["id"], control.pk)
        self.assertTrue(review.current["candidates"][0]["selected"])
        adjustment = self._record_group_delta(review)
        self.assertEqual(self._record_group_delta(review).pk, adjustment.pk)
        self.assertNotIn(b"90.00", bytes(adjustment.amount_ciphertext))
        self.assertEqual(role_group_correction_snapshot(adjustment)["original"]["candidates"][0]["id"], host.pk)
        confirm_payroll_adjustment(adjustment.pk)
        with self.assertRaisesMessage(RoleGroupError, "入账基线已有变化"):
            self._record_group_delta(first)
        with self.assertRaisesMessage(ValidationError, "已有历史绩效补差依据"):
            self._batch("GROUP_DELTA_ORIGIN", supersedes_id=line.payroll_record.batch_id, change_reason="不得覆盖原工资")
        supplement = self._batch("GROUP_DELTA_ONE", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        prepared = prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])
        frozen = confirm_payroll_gross(prepared.pk)
        self.assertTrue(review_role_group_correction(line.pk).waiting_for_payroll)
        self.assertEqual(payroll_amounts(frozen)["gross_amount"], "30.00")
        other_batch = self._batch("GROUP_DELTA_OTHER", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        with self.assertRaisesMessage(ValidationError, "已计入有效工资批次"):
            prepare_payroll(batch_id=other_batch.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])
        with self.assertRaisesMessage(ValidationError, "已有历史绩效补差依据"):
            self._batch("GROUP_DELTA_ONE", supersedes_id=supplement.pk, batch_kind_code=PayrollBatch.Kind.SUPPLEMENT,
                        change_reason="不得覆盖已确认补差")
        self._confirm_net(frozen)
        close_payroll_batch(supplement.pk)
        self._result("CONTROL", "95", policy, prior=control)
        incremental = review_role_group_correction(line.pk)
        self.assertEqual((incremental.baseline_amount, incremental.delta), (Decimal("90"), Decimal("5")))
        self.assertEqual(payroll_amounts(line.payroll_record)["gross_amount"], "5060.00")
        self.assertEqual(payroll_role_group_snapshot(line.payroll_record)[0]["adopted_amount"], "60.00")

    def test_role_group_delta_rechecks_unadopted_versions_and_can_cancel_pending_when_delta_zero(self):
        line, policy, host, control = self._original_group_payroll()
        updated = self._result("HOST", "65", policy, prior=host)
        review = review_role_group_correction(line.pk)
        stale = self._record_group_delta(review)
        self._result("CONTROL", "31", policy, prior=control)
        with self.assertRaisesMessage(RoleGroupError, "入账基线已有变化"):
            confirm_payroll_adjustment(stale.pk)
        replaced_review = review_role_group_correction(line.pk)
        replacement = self._record_group_delta(replaced_review, replace_pending_id=stale.pk)
        self.assertEqual(replacement.supersedes_id, stale.pk)
        confirm_payroll_adjustment(replacement.pk)
        supplement = self._batch("GROUP_DELTA_CHANGED", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        draft = prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[replacement.pk])
        back_to_baseline = self._result("HOST", "60", policy, prior=updated)
        with self.assertRaisesMessage(RoleGroupError, "入账基线已有变化"):
            confirm_payroll_gross(draft.pk)
        returned = review_role_group_correction(line.pk)
        self.assertTrue(returned.can_submit)
        cancelled = self._record_group_delta(returned, replace_pending_id=replacement.pk)
        self.assertEqual(cancelled.status_code, RecordStatus.VOID)
        self.assertEqual(self._record_group_delta(returned, replace_pending_id=replacement.pk).pk, cancelled.pk)
        self.assertIsNone(review_role_group_correction(line.pk).pending)
        self._result("HOST", "67", policy, prior=back_to_baseline)
        fresh = self._record_group_delta(review_role_group_correction(line.pk))
        self.assertEqual(fresh.supersedes_id, cancelled.pk)
        self.assertEqual(role_group_correction_snapshot(fresh)["delta_amount"], "7.00")

    def test_role_group_delta_negative_is_signed_but_standalone_negative_gross_is_blocked(self):
        line, policy, host, _ = self._original_group_payroll()
        self._result("HOST", "45", policy, prior=host)
        review = review_role_group_correction(line.pk)
        self.assertEqual(review.delta, Decimal("-15"))
        adjustment = confirm_payroll_adjustment(self._record_group_delta(review).pk)
        self.assertEqual(role_group_correction_snapshot(adjustment)["delta_amount"], "-15.00")
        with self.assertRaisesMessage(ValidationError, "须采用独立补差批次"):
            self._prepare(self._batch("GROUP_DELTA_REGULAR"), adjustment_ids=[adjustment.pk])
        supplement = self._batch("GROUP_DELTA_NEGATIVE", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
        with self.assertRaisesMessage(ValidationError, "应发为负数"):
            prepare_payroll(batch_id=supplement.pk, employment_id=self.job.pk, adjustment_ids=[adjustment.pk])
        self.assertFalse(supplement.records.exists())

    def test_role_group_delta_preview_registration_and_frozen_details_endpoints(self):
        line, policy, host, _ = self._original_group_payroll()
        self._result("HOST", "66", policy, prior=host)
        base = "/api/preview/payroll/"
        corrections = base + "role-group-corrections/"
        with override_settings(ROOT_URLCONF="apps.pm.tests.payroll_preview_urls", MBOSS_BUSINESS_PREVIEW=True), patch(
            "apps.pm.tests.business_preview_urls.PREVIEW_DATABASE", re.compile(re.escape(settings.DATABASES["default"]["NAME"])),
        ):
            items = self.client.get(corrections, {"period_month": self.month.isoformat()}).json()["items"]
            self.assertEqual([row["id"] for row in items], [line.pk])
            self.assertIn("ROLE_SET", items[0]["label"])
            review = self.client.get(f"{corrections}{line.pk}/review/").json()
            self.assertEqual(review["delta_amount"], "6.00")
            self.assertTrue(review["can_submit"])
            body = {"original_line_id": line.pk, "period_month": self.month.isoformat(), "reason": "整组核对"}
            rejected = self.client.post(corrections, {**body, "preview_token": "0" * 64}, content_type="application/json")
            self.assertEqual(rejected.json()["role_group_validation"], "role_group_correction_stale")
            saved = self.client.post(corrections, {**body, "preview_token": review["preview_token"]}, content_type="application/json")
            self.assertEqual(saved.status_code, 201)
            adjustment_id = saved.json()["id"]
            confirmed = self.client.post(f"{base}adjustments/{adjustment_id}/confirm/", {}, content_type="application/json")
            self.assertEqual(confirmed.status_code, 200)
            choices = self.client.get(base, {"period_month": self.month.isoformat()}).json()["adjustments"]
            self.assertIn({"label": "互斥角色组补差 · V1", "id": adjustment_id},
                          [{"label": row["label"], "id": row["id"]} for row in choices if row["current"]])
            batch = self._batch("GROUP_DELTA_HTTP", batch_kind_code=PayrollBatch.Kind.SUPPLEMENT)
            gross = confirm_payroll_gross(prepare_payroll(
                batch_id=batch.pk, employment_id=self.job.pk, adjustment_ids=[adjustment_id],
            ).pk)
            details = self.client.get(f"{base}{gross.pk}/").json()
            original = self.client.get(f"{base}{line.payroll_record_id}/").json()
        self.assertEqual(details["role_group_corrections"][0]["delta_amount"], "6.00")
        self.assertEqual(details["role_group_corrections"][0]["current"]["adopted_amount"], "66.00")
        self.assertEqual(original["performance_role_groups"][0]["adopted_amount"], "60.00")
