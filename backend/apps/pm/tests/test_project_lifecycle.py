"""项目生命周期与手工填报月度目标保留历史的业务回归。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client, ConfirmationStatus, LiveRoom, LiveSession, Project, ProjectRoom, ProjectTerms
from apps.pm.services.operations import record_project_member
from apps.pm.services.project_lifecycle import (
    StaleBudgetSuggestion, confirm_monthly_target, end_project, get_scope_weight_candidates, record_monthly_target,
    replace_project_rooms, replace_project_roster, revise_project, revise_project_terms, suggest_day_weight_targets,
    suggest_scope_weight_targets,
)


class ProjectLifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.month = date(2026, 10, 1)
        cls.zone = ZoneInfo("Asia/Shanghai")
        cls.ops = Department.objects.create(code="ops", name="运营部")
        cls.sales = Department.objects.create(code="sales", name="销售部")
        client = Client.objects.create(
            client_code="C2026100001", code_month=cls.month, sequence_no=1, name="项目客户",
            create_request_key="client-1", create_request_fingerprint="c" * 64,
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026100001", code_month=cls.month, sequence_no=1, name="初始品牌",
            create_request_key="project-1", create_request_fingerprint="p" * 64, department=cls.ops, starts_on=cls.month,
        )
        cls.original = cls.project.versions.create(
            revision_no=1, effective_from_at=datetime(2026, 10, 1, tzinfo=cls.zone),
            department=cls.ops, department_name_snapshot=cls.ops.name, project_name_snapshot=cls.project.name,
            project_status_code=cls.project.status_code, recorded_at=timezone.now(),
        )
        cls.first_room = LiveRoom.objects.create(room_code="01", name="原直播间")
        cls.second_room = LiveRoom.objects.create(room_code="02", name="新直播间")
        cls.room_link = ProjectRoom.objects.create(
            project=cls.project, room=cls.first_room, valid_from=cls.month,
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.member = Employee.objects.create(full_name="项目负责人")
        cls.host = Employee.objects.create(full_name="项目主播")

    def test_attribute_revisions_preserve_historical_snapshot_and_close_project_dates(self):
        effective_at = datetime(2026, 10, 2, 9, tzinfo=self.zone)
        new = revise_project(
            project_id=self.project.pk, expected_revision_no=1, effective_at=effective_at, change_reason="部门转交",
            name="更新品牌", department_id=self.sales.pk, health_code="GREEN",
        )
        self.original.refresh_from_db()
        self.assertEqual(self.original.department_name_snapshot, "运营部")
        self.assertEqual(self.original.effective_to_at, effective_at)
        self.assertEqual(new.department_name_snapshot, "销售部")
        with self.assertRaises(ValidationError):
            revise_project(
                project_id=self.project.pk, expected_revision_no=1, effective_at=effective_at,
                change_reason="旧版本", name="无法覆盖",
            )
        ended = end_project(project_id=self.project.pk, expected_revision_no=2, ends_on=date(2026, 10, 5), change_reason="项目结项")
        self.project.refresh_from_db()
        self.room_link.refresh_from_db()
        self.assertEqual(ended.effective_from_at, datetime(2026, 10, 6, tzinfo=self.zone))
        self.assertEqual((self.project.status_code, self.room_link.valid_to), (Project.Status.ENDED, date(2026, 10, 6)))

    def test_room_and_terms_changes_guard_facts_and_keep_explicit_rates(self):
        cutoff = date(2026, 10, 4)
        started = datetime(2026, 10, 4, 9, tzinfo=self.zone)
        LiveSession.objects.create(
            project_room=self.room_link, project_version=self.original, session_key="committed-live",
            actual_start_at=started, actual_end_at=started + timedelta(hours=2),
        )
        with self.assertRaises(ValidationError):
            replace_project_rooms(project_id=self.project.pk, effective_on=cutoff, room_ids=[self.second_room.pk], change_reason="换直播间")
        active = replace_project_rooms(
            project_id=self.project.pk, effective_on=cutoff + timedelta(days=1), room_ids=[self.second_room.pk], change_reason="换直播间",
        )
        self.assertEqual([row.room_id for row in active], [self.second_room.pk])
        roster = replace_project_roster(
            project_id=self.project.pk, effective_on=cutoff, leader_id=self.member.pk,
            host_ids=[self.host.pk], change_reason="确认项目名单",
        )
        self.assertEqual({row.role_code for row in roster}, {"PROJECT_LEAD", "HOST"})
        original = ProjectTerms.objects.create(
            project=self.project, valid_from=self.month, revision_no=1, commission_kind_code="RATE",
            commission_rate="0.02", status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        revised = revise_project_terms(
            project_id=self.project.pk, effective_on=cutoff, terms_reference="明确条款", commission_kind_code="RATE",
            commission_rate="0.03", settlement_rate="0.15", invoice_tax_rate="0.06", base_service_fee="0",
        )
        original.refresh_from_db()
        self.assertEqual((original.valid_to, original.commission_rate), (cutoff, Decimal("0.02")))
        self.assertEqual((revised.commission_rate, revised.settlement_rate), (Decimal("0.03"), Decimal("0.15")))

    def test_manual_budget_correction_keeps_original_breakdown_and_roi_independent(self):
        participant = record_project_member(project_id=self.project.pk, employee_id=self.host.pk, role_code="MANAGER", valid_from=self.month)
        args = {"project_id": self.project.pk, "period_month": self.month, "target_roi": "2.5"}
        lines = [
            {"target_scope_code": "DAY", "business_date": date(2026, 10, 3), "metric_code": "ROI", "target_value": "3"},
            {"target_scope_code": "EMPLOYEE", "member_id": participant.pk, "metric_code": "ROI", "target_value": "2"},
        ]
        target = record_monthly_target(**args, request_key="request-1", breakdowns=lines)
        self.assertEqual(record_monthly_target(**args, request_key="request-1", breakdowns=lines).pk, target.pk)
        with self.assertRaises(ValidationError):
            record_monthly_target(**args, request_key="request-1", breakdowns=[])
        confirm_monthly_target(target.pk)
        new_target = record_monthly_target(
            **args, request_key="request-2", supersedes_id=target.pk, change_reason="重新核对日目标", breakdowns=[lines[1]],
        )
        self.assertEqual(confirm_monthly_target(new_target.pk).supersedes_id, target.pk)
        self.assertEqual(target.breakdowns.count(), 2)
        self.assertEqual(new_target.breakdowns.count(), 1)

    def test_project_end_does_not_count_superseded_or_draft_correction_as_live(self):
        cutoff = date(2026, 10, 5)
        original_start = datetime(2026, 10, 6, 9, tzinfo=self.zone)
        corrected_start = datetime(2026, 10, 4, 9, tzinfo=self.zone)
        original = LiveSession.objects.create(
            project_room=self.room_link, project_version=self.original, session_key="changed-live-cutoff",
            actual_start_at=original_start, actual_end_at=original_start + timedelta(hours=2),
            business_date=original_start.date(), status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        fields = {"project_room": self.room_link, "project_version": self.original, "session_key": original.session_key,
                  "correction_reason": "核对实际实播时间"}
        corrected = LiveSession.objects.create(
            **fields, revision_no=2, supersedes=original, actual_start_at=corrected_start,
            actual_end_at=corrected_start + timedelta(hours=2), business_date=corrected_start.date(),
            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        LiveSession.objects.create(
            **fields, revision_no=3, supersedes=corrected, actual_start_at=original_start,
            actual_end_at=original_start + timedelta(hours=2), business_date=original_start.date(),
        )
        end_project(project_id=self.project.pk, expected_revision_no=1, ends_on=cutoff, change_reason="明确项目结束")
        original.refresh_from_db()
        self.assertEqual(original.business_date, original_start.date())

    def test_calendar_budget_keeps_frozen_days_and_zero_amount_on_retry(self):
        # 月中立项，首版含三个自然日。项目缩期后原请求重送返回原稿，确认须重新分解。
        self.project.starts_on = date(2026,10,30)
        self.project.ends_on = date(2026,11,3)
        self.project.save(update_fields=["starts_on","ends_on"])
        inputs = dict(project_id=self.project.pk,period_month=date(2026,11,1),split_by_calendar=True,
                      target_gsv="0",target_settlement="0.02",target_roi="0")
        first = record_monthly_target(request_key="first",**inputs)
        self.assertEqual(list(first.breakdowns.filter(metric_code="SETTLEMENT").order_by("business_date")
                              .values_list("target_value",flat=True)),[Decimal("0"),Decimal("0"),Decimal("0.02")])
        self.project.ends_on = date(2026,11,1)
        self.project.save(update_fields=["ends_on"])
        self.assertEqual(record_monthly_target(request_key="first",**inputs).pk,first.pk)
        with self.assertRaises(StaleBudgetSuggestion):
            confirm_monthly_target(first.pk)
        current=record_monthly_target(request_key="one-day",supersedes_id=first.pk,change_reason="项目缩期",**inputs)
        confirm_monthly_target(current.pk)
        self.assertEqual(current.breakdowns.count(),2)
        self.assertEqual(current.breakdowns.get(metric_code="GSV").target_value,Decimal("0"))
        self.assertEqual(current.breakdowns.get(metric_code="SETTLEMENT").target_value,Decimal("0.02"))

    def _weights(self):
        return [{"business_date": "2026-10-01", "weight": "1"}, {"business_date": "2026-10-02", "weight": "2"}]

    def test_day_weight_preview_and_adoption_keep_each_metric_exact(self):
        root = "/api/preview/project-lifecycle/targets/"
        preview_url = root + "day-weight-suggestion/"
        amounts = {"target_gsv": "16000.000001", "target_settlement": "1000.00", "target_roi": "2"}
        base = {"project_id": self.project.pk, "period_month": self.month.isoformat(), **amounts}
        payload = {**base, "day_weights": self._weights(), "tail_day": "2026-10-02"}
        self.assertEqual(self.client.post(preview_url, payload, content_type="application/json").status_code, 404)
        with override_settings(ROOT_URLCONF="apps.pm.tests.project_lifecycle_preview_urls", MBOSS_BUSINESS_PREVIEW=True):
            response = self.client.post(preview_url, payload, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(self.project.monthly_targets.exists())
            suggestion = response.json()
            self.assertEqual([(row["target_gsv"], row["target_settlement"]) for row in suggestion["days"]],
                             [("5333.333333", "333.33"), ("10666.666668", "666.67")])
            self.assertEqual(suggestion["days"][1]["gsv_tail"], "0.000001")
            self.assertEqual(suggestion["days"][1]["settlement_tail"], "0.01")
            self.assertEqual(suggestion["target_roi"], "2.000000")
            adoption = {"basis": suggestion["basis"], "digest": suggestion["digest"]}
            # 手工成员目标保留独立层级。对同一指标再加业务日目标会破坏守恒。
            member = record_project_member(
                project_id=self.project.pk, employee_id=self.host.pk, role_code="MANAGER", valid_from=self.month,
            )
            member_line = {"target_scope_code": "EMPLOYEE", "metric_code": "GSV", "member_id": member.pk, "target_value": "100"}
            draft = {**base, "request_key": "weight-1", "day_weight_suggestion": adoption, "breakdowns": [member_line]}
            rejected = self.client.post(root, draft | {"breakdowns": [
                {"target_scope_code": "DAY", "metric_code": "GSV", "business_date": "2026-10-03", "target_value": "1"},
            ]}, content_type="application/json")
            self.assertEqual(rejected.status_code, 400)
            created = self.client.post(root, draft, content_type="application/json")
            self.assertEqual(created.status_code, 201)
            target = self.project.monthly_targets.get()
            self.assertEqual(target.decomposition_rule_version, "PM_DAY_WEIGHT_V1")
            self.assertEqual(target.original_budget_payload["day_weight_suggestion"]["digest"], suggestion["digest"])
            self.assertEqual(self.client.post(root, draft, content_type="application/json").json()["id"], target.pk)
            confirm = self.client.post(f"{root}{target.pk}/confirm/", {}, content_type="application/json")
            self.assertEqual(confirm.status_code, 200)
            self.assertEqual(confirm.json()["status_code"], "CONFIRMED")
            self.assertEqual(confirm.json()["day_weight_basis"]["tail_day"], "2026-10-02")
            self.assertEqual(target.breakdowns.count(), 5)
            self.assertEqual(target.target_roi, Decimal("2"))
            self.assertFalse(target.breakdowns.filter(metric_code="ROI").exists())

    def test_day_weight_zero_missing_and_invalid_basis(self):
        base = {"project_id": self.project.pk, "period_month": self.month, "target_settlement": "0.02"}
        days = [{"business_date": f"2026-10-0{index}", "weight": "1"} for index in range(1, 5)]
        result = suggest_day_weight_targets(**base, day_weights=days, tail_day="2026-10-04")
        self.assertEqual([row["target_settlement"] for row in result["days"]], ["0.00", "0.00", "0.00", "0.02"])
        self.assertTrue(all(row["target_gsv"] is None for row in result["days"]))
        for bad_weights, tail in (
            ([days[0], days[0]], "2026-10-01"),
            ([days[0] | {"weight": "0"}], "2026-10-01"),
            ([days[0]], "2026-10-02"),
            ([days[0] | {"business_date": "2026-11-01"}], "2026-11-01"),
        ):
            with self.subTest(bad_weights=bad_weights, tail=tail), self.assertRaises(ValidationError):
                suggest_day_weight_targets(**base, day_weights=bad_weights, tail_day=tail)

    def test_day_weight_rejects_changed_budget_and_project_period(self):
        base = {"project_id": self.project.pk, "period_month": self.month, "target_gsv": "100"}
        suggestion = suggest_day_weight_targets(**base, day_weights=self._weights(), tail_day="2026-10-02")
        adoption = {"basis": suggestion["basis"], "digest": suggestion["digest"]}
        with self.assertRaises(StaleBudgetSuggestion):
            record_monthly_target(**(base | {"target_gsv": "200"}), request_key="stale-weight", day_weight_suggestion=adoption)
        target = record_monthly_target(**base, request_key="weight-current", day_weight_suggestion=adoption)
        end_project(project_id=self.project.pk, expected_revision_no=1, ends_on=date(2026, 10, 5), change_reason="更正项目有效期间")
        with self.assertRaises(StaleBudgetSuggestion):
            confirm_monthly_target(target.pk)
        target.refresh_from_db()
        self.assertEqual(target.status_code, "DRAFT")
        self.assertEqual(target.breakdowns.count(), 2)

    def _scope_basis(self, scope, *objects):
        return {"scope_code": scope, "tail_id": objects[-1].pk,
                "weights": [{"object_id": row.pk, "weight": str(index)} for index, row in enumerate(objects, start=1)]}

    def _scope_suggestion(self, scope, *objects, **values):
        return suggest_scope_weight_targets(project_id=self.project.pk, period_month=self.month,
                                            **self._scope_basis(scope, *objects), **values)

    @staticmethod
    def _adoption(suggestion):
        return {key: suggestion[key] for key in ("basis", "digest")}

    def test_room_and_employee_weight_suggestions_are_independently_conserved(self):
        cutoff = date(2026, 10, 16)
        self.room_link.valid_to = cutoff
        self.room_link.save(update_fields=["valid_to"])
        second = ProjectRoom.objects.create(project=self.project, room=self.second_room, valid_from=cutoff,
                                            status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        host = record_project_member(project_id=self.project.pk, project_room_id=self.room_link.pk, employee_id=self.host.pk,
                                     role_code="HOST", valid_from=date(2026, 10, 5), valid_to=cutoff)
        manager = record_project_member(project_id=self.project.pk, employee_id=self.member.pk,
                                        role_code="MANAGER", valid_from=self.month)
        candidates = get_scope_weight_candidates(project_id=self.project.pk, period_month=self.month)
        self.assertEqual([(row["project_room_id"], row["overlap_from"], row["overlap_through"]) for row in candidates["room_options"]],
                         [(self.room_link.pk, "2026-10-01", "2026-10-15"), (second.pk, "2026-10-16", "2026-10-31")])
        self.assertEqual(next(row for row in candidates["member_options"] if row["object_id"] == host.pk)["overlap_through"],
                         "2026-10-15")
        amounts = {"target_gsv": "16000.000001", "target_settlement": "1000.00", "target_roi": "2"}
        room_plan = self._scope_suggestion("ROOM", self.room_link, second, **amounts)
        member_plan = self._scope_suggestion("EMPLOYEE", host, manager, **amounts)
        for plan in (room_plan, member_plan):
            self.assertEqual([(row["target_gsv"], row["target_settlement"]) for row in plan["items"]],
                             [("5333.333333", "333.33"), ("10666.666668", "666.67")])
            self.assertEqual((plan["items"][1]["gsv_tail"], plan["items"][1]["settlement_tail"], plan["target_roi"]),
                             ("0.000001", "0.01", "2.000000"))
        self.assertFalse(self.project.monthly_targets.exists())

        args = {"project_id": self.project.pk, "period_month": self.month, **amounts}
        day = suggest_day_weight_targets(**args, day_weights=self._weights(), tail_day="2026-10-02")
        plan = record_monthly_target(**args, request_key="separate-weighted-dimensions", day_weight_suggestion=self._adoption(day),
                                     scope_weight_suggestions=[self._adoption(member_plan), self._adoption(room_plan)])
        self.assertEqual(confirm_monthly_target(plan.pk).status_code, ConfirmationStatus.CONFIRMED)
        for scope in ("DAY", "ROOM", "EMPLOYEE"):
            lines = plan.breakdowns.filter(target_scope_code=scope)
            self.assertEqual(sum(lines.filter(metric_code="GSV").values_list("target_value", flat=True)), Decimal("16000.000001"))
            self.assertEqual(sum(lines.filter(metric_code="SETTLEMENT").values_list("target_value", flat=True)), Decimal("1000.00"))
            self.assertFalse(lines.filter(metric_code="ROI").exists())
        adopted = plan.original_budget_payload["scope_weight_suggestions"]
        self.assertEqual(adopted[0]["evidence"]["items"], room_plan["items"])
        self.assertEqual(adopted[1]["evidence"]["items"], member_plan["items"])
        self.assertEqual(plan.breakdowns.filter(target_scope_code="ROOM", project_room_id=second.pk).count(), 2)
        self.assertEqual(plan.breakdowns.filter(target_scope_code="EMPLOYEE", member_id=manager.pk).count(), 2)

    def test_weighted_identity_deduplication_and_invalid_candidates(self):
        host = record_project_member(project_id=self.project.pk, project_room_id=self.room_link.pk, employee_id=self.host.pk,
                                     role_code="HOST", valid_from=self.month)
        also_manager = record_project_member(project_id=self.project.pk, employee_id=self.host.pk,
                                             role_code="MANAGER", valid_from=self.month)
        cutoff = date(2026, 10, 16)
        self.room_link.valid_to = cutoff
        self.room_link.save(update_fields=["valid_to"])
        reopened = ProjectRoom.objects.create(project=self.project, room=self.first_room, valid_from=cutoff,
                                              status_code=ConfirmationStatus.CONFIRMED, confirmed_at=timezone.now())
        draft = ProjectRoom.objects.create(project=self.project, room=self.second_room, valid_from=self.month)
        with self.assertRaisesMessage(ValidationError, "同一员工"):
            self._scope_suggestion("EMPLOYEE", host, also_manager, target_gsv="100")
        with self.assertRaisesMessage(ValidationError, "同一直播间"):
            self._scope_suggestion("ROOM", self.room_link, reopened, target_gsv="100")
        with self.assertRaises(ValidationError):
            self._scope_suggestion("ROOM", draft, target_gsv="100")
        with self.assertRaises(ValidationError):
            self._scope_suggestion("ROOM", reopened, target_roi="3")
        zero = self._scope_suggestion("ROOM", reopened, target_settlement="0")
        self.assertEqual((zero["items"][0]["target_gsv"], zero["items"][0]["target_settlement"]), (None, "0.00"))

    def test_weighted_budget_replay_returns_frozen_result_after_room_relation_changes(self):
        args = {"project_id": self.project.pk, "period_month": self.month, "target_gsv": "100.000001"}
        suggestion = self._scope_suggestion("ROOM", self.room_link, target_gsv=args["target_gsv"])
        request = {**args, "request_key": "frozen-room-retry", "scope_weight_suggestions": [self._adoption(suggestion)]}
        target = record_monthly_target(**request)
        replace_project_rooms(project_id=self.project.pk, effective_on=date(2026, 10, 15),
                              room_ids=[self.second_room.pk], change_reason="明确调整项目房间")
        self.assertEqual(record_monthly_target(**request).pk, target.pk)
        with self.assertRaises(StaleBudgetSuggestion):
            confirm_monthly_target(target.pk)
        with self.assertRaises(ValidationError):
            record_monthly_target(**(request | {"target_gsv": "200.000001"}))
        frozen = target.original_budget_payload["scope_weight_suggestions"][0]["evidence"]["items"][0]
        self.assertEqual(frozen["overlap_through"], "2026-10-31")
        self.assertEqual(target.breakdowns.get().project_room_id, self.room_link.pk)

    def test_scope_adoption_checks_members_at_save_and_checks_weighted_rows_at_confirmation(self):
        manager = record_project_member(project_id=self.project.pk, employee_id=self.member.pk,
                                        role_code="MANAGER", valid_from=self.month)
        values = {"target_gsv": "100", "target_roi": "2"}
        args = {"project_id": self.project.pk, "period_month": self.month, **values}
        suggestion = self._scope_suggestion("EMPLOYEE", manager, **values)
        manager.valid_to = date(2026, 10, 9)
        manager.save(update_fields=["valid_to"])
        with self.assertRaises(StaleBudgetSuggestion):
            record_monthly_target(**args, request_key="stale-member", scope_weight_suggestions=[self._adoption(suggestion)])
        revised = self._scope_suggestion("EMPLOYEE", manager, **values)
        request = {**args, "request_key": "current-member", "scope_weight_suggestions": [self._adoption(revised)]}
        duplicate = {"target_scope_code": "EMPLOYEE", "metric_code": "GSV", "member_id": manager.pk, "target_value": "10"}
        with self.assertRaises(ValidationError):
            record_monthly_target(**request, breakdowns=[duplicate])
        independent = duplicate | {"metric_code": "ROI", "target_value": "2.5"}
        target = record_monthly_target(**request, breakdowns=[independent])
        target.breakdowns.filter(metric_code="GSV").update(target_value=Decimal("99.000000"))
        with self.assertRaises(StaleBudgetSuggestion):
            confirm_monthly_target(target.pk)
