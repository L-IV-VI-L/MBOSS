"""验证绩效配置、试算与有效适用关系的业务入口。"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.models import Employee, MemberPlan, RecordStatus
from apps.hr.services.performance import (
    confirm_member_plan,
    create_plan,
    create_plan_version,
    resolve_member_plan,
    trial_plan_version,
)
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, Project, ProjectMember, ProjectRoom


NOVEMBER = date(2026, 11, 1)
DECEMBER = date(2026, 12, 1)
GSV_INPUT = {"code": "gsv", "value_type": "DECIMAL", "unit_code": "CNY"}
GSV_TIMES_RATE = {
    "kind": "call",
    "operator": "MUL",
    "arguments": [{"kind": "input", "code": "gsv"}, {"kind": "parameter", "code": "rate"}],
}
GSV_SAMPLE = {"inputs": {"gsv": "10000.5"}, "expected": "100.01"}


class PerformancePlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        department = Department.objects.create(code="sales", name="业务部")
        client = Client.objects.create(
            client_code="C2026110001", code_month=NOVEMBER, sequence_no=1, name="样例客户",
            create_request_key="fixture-client", create_request_fingerprint="c" * 64,
        )
        cls.project = Project.objects.create(
            client=client, project_code="P2026110001", code_month=NOVEMBER, sequence_no=1, name="样例品牌",
            create_request_key="fixture-project", create_request_fingerprint="p" * 64,
            department=department, starts_on=NOVEMBER,
        )
        room = LiveRoom.objects.create(room_code="01", name="一号直播间")
        cls.room = ProjectRoom.objects.create(
            project=cls.project, room=room, valid_from=NOVEMBER, status_code=RecordStatus.CONFIRMED,
            confirmed_at=timezone.now(),
        )
        cls.manager = Employee.objects.create(full_name="样例管理人员")
        ProjectMember.objects.create(
            project=cls.project, employee=cls.manager, role_code="MANAGER", role_name_snapshot="部门经理",
            valid_from=NOVEMBER, status_code=RecordStatus.CONFIRMED, confirmed_at=timezone.now(),
        )
        cls.plan = create_plan(plan_code="fixture_plan", name="样例绩效")

    def _gsv_version(self, rate="0.01", **options):
        return create_plan_version(
            plan_id=self.plan.pk, valid_from=NOVEMBER, expression=GSV_TIMES_RATE, input_schema=[GSV_INPUT],
            parameter_values=[{"code": "rate", "value_type": "DECIMAL", "unit_code": "RATIO", "value": rate}],
            **options,
        )

    def _room_binding(self, version, samples, **changes):
        scope = {"scope_code": MemberPlan.Scope.ROOM, "scope_id": self.room.pk, "role_code": "HOST"}
        return confirm_member_plan(
            version_id=version.pk, samples=samples, **{**scope, "valid_from": NOVEMBER, **changes},
        )

    def test_confirmation_requires_reproduced_sample_and_pins_exact_version(self):
        first_version = self._gsv_version()
        self.assertEqual(trial_plan_version(version_id=first_version.pk, inputs=GSV_SAMPLE["inputs"]), Decimal("100.01"))
        with self.assertRaises(ValidationError):
            self._room_binding(first_version, [])
        with self.assertRaises(ValidationError):
            self._room_binding(first_version, [{"inputs": {}, "expected": "0"}])
        with self.assertRaises(ValidationError):
            self._room_binding(first_version, [{"inputs": GSV_SAMPLE["inputs"], "expected": "100.00"}])
        first_version.refresh_from_db()
        self.assertEqual(first_version.status_code, RecordStatus.DRAFT)
        self.assertFalse(MemberPlan.objects.exists())

        original = self._room_binding(first_version, [GSV_SAMPLE])
        second_version = self._gsv_version("0.02")
        resolved = resolve_member_plan(scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk, role_code="HOST", on_date=NOVEMBER)
        self.assertEqual(resolved.pk, original.pk)
        self.assertEqual(resolved.plan_version_id, first_version.pk)
        self.assertEqual(resolved.plan_version.status_code, RecordStatus.CONFIRMED)
        self.assertEqual(resolved.trial_snapshot["samples"], [{**GSV_SAMPLE, "actual": "100.01"}])

        corrected_sample = {"inputs": GSV_SAMPLE["inputs"], "expected": "200.01"}
        with self.assertRaises(ValidationError):
            self._room_binding(second_version, [corrected_sample])
        corrected = self._room_binding(
            second_version, [corrected_sample], supersedes_id=original.pk, change_reason="获准调整样例规则",
        )
        self.assertEqual(corrected.revision_no, 2)
        self.assertEqual(corrected.plan_version_id, second_version.pk)
        self.assertEqual(
            resolve_member_plan(scope_code=MemberPlan.Scope.ROOM, scope_id=self.room.pk, role_code="HOST", on_date=NOVEMBER).pk,
            corrected.pk,
        )
        original.refresh_from_db()
        self.assertEqual(original.trial_snapshot["samples"][0]["actual"], "100.01")

    def test_room_policy_can_be_reused_but_conflicting_identity_or_binding_is_rejected(self):
        policy = {"policy_code": "room_roles", "policy_revision": 1, "project_room_id": self.room.pk,
                  "mode": "MUTEX", "role_codes": ["HOST", "CONTROL"]}
        first = self._gsv_version(role_merge_policy=policy)
        self.assertEqual(first.role_merge_policy["policy_code"], "ROOM_ROLES")
        self.assertEqual(trial_plan_version(version_id=first.pk, inputs=GSV_SAMPLE["inputs"]), Decimal("100.01"))
        with self.assertRaisesMessage(ValidationError, "相同规则编号和版本已有不同定义"):
            self._gsv_version(role_merge_policy=policy | {"role_codes": ["CONTROL", "HOST"]})
        with self.assertRaisesMessage(ValidationError, "所选品牌直播间和声明的角色"):
            self._room_binding(first, [GSV_SAMPLE], role_code="OPERATOR")
        self._room_binding(first, [GSV_SAMPLE])
        second = self._gsv_version(role_merge_policy=first.role_merge_policy)
        self._room_binding(second, [GSV_SAMPLE], role_code="CONTROL")
        first.role_merge_policy = first.role_merge_policy | {"role_codes": ["CONTROL", "HOST"]}
        first.save(update_fields=["role_merge_policy"])
        with self.assertRaisesMessage(ValidationError, "方案配置已变更"):
            trial_plan_version(version_id=first.pk, inputs=GSV_SAMPLE["inputs"])

    def test_project_and_managed_project_bindings_use_fixed_amount(self):
        version = create_plan_version(
            plan_id=self.plan.pk, valid_from=NOVEMBER, valid_to=DECEMBER, input_schema=[], parameter_values=[],
            expression={"kind": "constant", "value_type": "DECIMAL", "unit_code": "CNY", "value": "240.00"},
        )
        sample = {"inputs": {}, "expected": "240.00"}
        for scope_code, scope_id in (
            (MemberPlan.Scope.PROJECT, self.project.pk),
            (MemberPlan.Scope.MANAGED_PROJECTS, self.manager.pk),
        ):
            with self.subTest(scope_code=scope_code):
                scope = {"scope_code": scope_code, "scope_id": scope_id, "role_code": "MANAGER"}
                binding = confirm_member_plan(
                    version_id=version.pk, valid_from=NOVEMBER, valid_to=DECEMBER, samples=[sample], **scope,
                )
                self.assertEqual(resolve_member_plan(**scope, on_date=NOVEMBER).pk, binding.pk)
                with self.assertRaises(ValidationError):
                    resolve_member_plan(**scope, on_date=DECEMBER)

        with self.assertRaises(ValidationError):
            confirm_member_plan(
                version_id=version.pk, scope_code=MemberPlan.Scope.MANAGED_PROJECTS, scope_id=self.manager.pk,
                role_code="GENERAL_MANAGER", valid_from=NOVEMBER, valid_to=DECEMBER, samples=[sample],
            )
        with self.assertRaises(ValidationError):
            self._room_binding(version, [sample], role_code="MANAGER", valid_to=DECEMBER)

    def test_unsupported_configuration_and_floating_point_are_rejected(self):
        with self.assertRaises(ValidationError):
            create_plan_version(
                plan_id=self.plan.pk, valid_from=NOVEMBER, input_schema=[], parameter_values=[],
                expression={"kind": "call", "operator": "EVAL", "arguments": []},
            )
        nested = {"kind": "input", "code": "gsv"}
        for _ in range(8):
            nested = {"kind": "call", "operator": "ADD", "arguments": [nested, {"kind": "input", "code": "gsv"}]}
        with self.assertRaises(ValidationError):
            create_plan_version(
                plan_id=self.plan.pk, valid_from=NOVEMBER, input_schema=[GSV_INPUT], parameter_values=[], expression=nested,
            )
        version = self._gsv_version()
        for value in (12.3, "NaN", "1e9999999"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                trial_plan_version(version_id=version.pk, inputs={"gsv": value})

    def test_resolution_rejects_mismatched_version_or_stored_amount(self):
        version = self._gsv_version()
        binding = self._room_binding(version, [GSV_SAMPLE])
        scope = {"scope_code": MemberPlan.Scope.ROOM, "scope_id": self.room.pk, "role_code": "HOST", "on_date": NOVEMBER}
        snapshot = binding.trial_snapshot
        for invalid_snapshot in (
            {**snapshot, "plan_version_id": version.pk + 1},
            {**snapshot, "samples": [{**GSV_SAMPLE, "actual": "100.00"}]},
        ):
            MemberPlan.objects.filter(pk=binding.pk).update(trial_snapshot=invalid_snapshot)
            with self.assertRaises(ValidationError):
                resolve_member_plan(**scope)
