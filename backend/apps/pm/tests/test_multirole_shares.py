"""多岗普通经办、完整分母、加密历史、并列尾差、真实工资提成及旧版成本更正。"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.tests import test_performance_inputs as input_fixtures
from apps.hr.tests.test_custom_commission_month import MONTH
from apps.pm.allocation_models import LaborAllocationBatch
from apps.pm.models import Project, ProjectMember, ProjectVersion
from apps.pm.services.project_lifecycle import _midnight
from apps.pm.services import multirole_shares as shares
from apps.pm.services.allocations import (
    confirm_labor_allocation_batch,
    get_confirmed_project_allocations,
    record_labor_allocation_batch,
)
from apps.pm.services.count_shares import labor_basis_changed, project_basis, review, save_count_share
from apps.pm.tests.multirole_data import seed_multirole
from apps.pm.tests import test_allocations as allocation_fixtures
from apps.pm.tests.test_role_commission_labor import seed_controller
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MultiRoleWorkbenchTests(TestCase):
    url = "/api/pm/labor-shares/multi-"

    @classmethod
    def setUpTestData(cls):
        admin = User.objects.create_superuser("multirole_admin", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.env = seed_multirole(admin, catalog)
        cls.foreign = seed_multirole(admin, catalog)

    def post(self, operation, data):
        return self.client.post(self.url + operation + "/", data, content_type="application/json")

    def prepare(self):
        sign_in(self.client, self.env["MBOSS_E2E_MULTI_USER"], self.env["MBOSS_E2E_MULTI_PASSWORD"])
        base = {"cost_id": int(self.env["MBOSS_E2E_MULTI_COST_ID"]), "department_ids": []}
        preview = self.post("basis", base)
        self.assertEqual(preview.status_code, 200, preview.content)
        return {
            **base,
            "basis": preview.json()["basis"],
            "roles": {"CONTENT": {"amount": "500.01"}, "CONTROLLER": {"amount": "700"}},
        }

    def test_amount_balance_tail_correction_and_historic_memberships(self):
        data = self.prepare()
        calc = self.post("preview", data)
        self.assertEqual([p["amount"] for p in calc.json()["calculation"]["projects"]], ["250.01", "950.00"])
        data.update(prior_batch_id=None, reason="按当月两岗核定额")
        first = self.post("confirm", data)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json(), self.post("confirm", data).json())
        data["roles"] = {"CONTENT": {"amount": "400"}, "CONTROLLER": {"amount": "800.01"}}
        self.assertEqual(self.post("confirm", data).status_code, 400)
        data["prior_batch_id"] = first.json()["id"]
        second = self.post("confirm", data)
        self.assertEqual(second.json()["revision"], 2)
        cost = EmployeeMonthCost.objects.get(pk=data["cost_id"])
        ProjectMember.objects.filter(employee_id=cost.employee_id, role_code="CONTENT").update(
            valid_to=cost.period_month.replace(day=20)
        )
        history = self.post("history", {"cost_id": cost.pk}).json()["versions"]
        self.assertEqual([v["projects"][1]["amount"] for v in history], ["1000.01", "950.00"])
        self.assertTrue(labor_basis_changed(LaborAllocationBatch.objects.get(pk=second.json()["id"])))
        self.assertEqual(self.post("confirm", data).status_code, 400)
        with self.assertRaises(ValidationError):
            get_confirmed_project_allocations(
                batch_id=second.json()["id"],
                project_id=history[0]["projects"][0]["id"],
                period_month=cost.period_month,
            )
        self.assertNotIn("800.01", str(LaborAllocationBatch.objects.get(pk=second.json()["id"]).coverage_snapshot))

    def test_complete_roles_exact_cents_and_overflow_rejected_atomically(self):
        data = self.prepare()
        for roles in (
            {"CONTENT": {"amount": "1200.01"}},
            {"CONTENT": {"amount": "500.01"}, "CONTROLLER": {"amount": "699.99"}},
            {"CONTENT": {"amount": "-1"}, "CONTROLLER": {"amount": "1201.01"}},
            {"CONTENT": {"amount": "500.001"}, "CONTROLLER": {"amount": "700.009"}},
        ):
            self.assertEqual(
                self.post(
                    "confirm", {**data, "roles": roles, "prior_batch_id": None, "reason": "不完整"}
                ).status_code,
                400,
            )
        self.assertFalse(LaborAllocationBatch.objects.filter(rule_version="WB-MULTI-V1").exists())

    def test_manager_department_selection_and_partial_month_scope(self):
        data = self.prepare()
        cost = EmployeeMonthCost.objects.get(pk=data["cost_id"])
        assigned = list(Project.objects.filter(department_id=cost.department_id).order_by("pk"))
        ProjectMember.objects.create(
            project=assigned[0],
            employee_id=cost.employee_id,
            role_code="MANAGER",
            valid_from=cost.period_month,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        for p in assigned:
            opening = _midnight(cost.period_month if p == assigned[0] else cost.period_month.replace(day=10))
            ProjectVersion.objects.create(
                project=p,
                revision_no=1,
                department=cost.department,
                department_name_snapshot=cost.department.name,
                project_name_snapshot=p.name,
                project_status_code="ONGOING",
                effective_from_at=opening,
                recorded_at=opening,
            )
        scope = {"cost_id": cost.pk, "department_ids": [cost.department_id]}
        self.assertEqual(self.post("basis", scope).status_code, 403)
        sign_in(self.client, "multirole_admin", PASSWORD)
        resp = self.post("basis", scope)
        self.assertEqual(resp.status_code, 200, resp.content)
        manager = next(r for r in resp.json()["roles"] if r["group"] == "DEPT_MANAGER")
        self.assertEqual(manager["mode"], "MANUAL")
        self.assertEqual([p["id"] for p in manager["projects"]], [p.pk for p in assigned])

    def test_host_portion_requires_live_share_action_in_its_own_department(self):
        self.prepare()
        cost = EmployeeMonthCost.objects.get(pk=int(self.env["MBOSS_E2E_MULTI_COST_ID"]))
        project = Project.objects.filter(department_id=cost.department_id).first()
        ProjectMember.objects.create(
            project=project,
            employee_id=cost.employee_id,
            role_code="HOST",
            valid_from=cost.period_month,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        data = {"cost_id": cost.pk, "department_ids": []}
        self.assertEqual(self.post("basis", data).status_code, 403)
        from apps.core.tests.workbench_role_fixtures import create_operator

        create_operator(
            admin=User.objects.get(username="multirole_admin"),
            catalog=get_catalog(),
            username="both_share_rights",
            password=PASSWORD,
            department=cost.department,
            department_ids=[cost.department_id],
            menus=("pm.labor_share",),
            rights={"pm.labor_share": "view count_share create", "hr.employee_cost": "view", "pm.project": "view"},
        )
        sign_in(self.client, "both_share_rights", PASSWORD)
        report = self.post("basis", data)
        self.assertEqual(report.status_code, 200, report.content)
        roles = {
            "HOST": {"amount": "100", "projects": {str(project.pk): "100"}},
            "CONTENT": {"amount": "500.01"},
            "CONTROLLER": {"amount": "600"},
        }
        confirmed = self.post(
            "confirm",
            {
                **data,
                "roles": roles,
                "basis": report.json()["basis"],
                "prior_batch_id": None,
                "reason": "兼主播原单另验办理权限",
            },
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)

    def test_unauthorized_and_missing_project_reject_without_amounts(self):
        base = {"cost_id": int(self.env["MBOSS_E2E_MULTI_COST_ID"]), "department_ids": []}
        self.assertIn(self.post("basis", base).status_code, (401, 403))
        data = self.prepare()
        foreign = int(self.foreign["MBOSS_E2E_MULTI_COST_ID"])
        self.assertIn(self.post("basis", {**base, "cost_id": foreign}).status_code, (403, 404))
        self.assertIn(self.post("history", {"cost_id": foreign}).status_code, (403, 404))
        foreign_member = ProjectMember.objects.filter(
            employee_id=EmployeeMonthCost.objects.get(pk=foreign).employee_id
        ).first()
        ProjectMember.objects.create(
            project=foreign_member.project,
            employee_id=EmployeeMonthCost.objects.get(pk=base["cost_id"]).employee_id,
            role_code="CONTENT",
            valid_from=foreign_member.valid_from,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        resp = self.post("confirm", {**data, "prior_batch_id": None, "reason": "范围已变化"})
        self.assertIn(resp.status_code, (403, 404))
        self.assertNotContains(resp, "1200.01", status_code=resp.status_code)

    def test_old_unallocated_host_project_is_checked_on_switch_to_multi(self):
        base = self.prepare()
        cost = EmployeeMonthCost.objects.get(pk=base["cost_id"])
        other = EmployeeMonthCost.objects.get(pk=int(self.foreign["MBOSS_E2E_MULTI_COST_ID"]))
        hidden_id = Project.objects.filter(department_id=other.department_id).first().pk
        old = record_labor_allocation_batch(
            batch_code=f"WB-LIVE-{cost.period_month:%Y%m}-{cost.employee_id}",
            period_month=cost.period_month,
            rule_version="WB-HOST-MANUAL-V1",
            coverage_code="COMPANY",
            sources=[
                {
                    "employee_month_cost_id": cost.pk,
                    "personnel_group_code": "HOST",
                    "basis_note": "原主播人工待分摊",
                    "destinations": [],
                }
            ],
        )
        old.coverage_snapshot = {
            **old.coverage_snapshot,
            "host_manual": {"project_id": hidden_id, "decision": "DEFER", "basis": "old"},
        }
        old.save(update_fields=["coverage_snapshot"])
        confirm_labor_allocation_batch(old.pk)
        resp = self.post("basis", {"cost_id": cost.pk, "department_ids": []})
        self.assertEqual(resp.status_code, 403)


class MultiRolePaidCommissionTests(TestCase):
    def test_live_hours_and_midmonth_count_amount_preserve_actual_portions(self):
        class Scenario:
            _member = allocation_fixtures.LaborAllocationTests._member
            _live = allocation_fixtures.LaborAllocationTests._live
            _cost = allocation_fixtures.LaborAllocationTests._cost

        allocation_fixtures.LaborAllocationTests.setUpTestData.__func__(Scenario)
        scene = Scenario()
        cost = scene._cost("1200")
        a, b, _ = scene.projects
        scene._live(a, "MIX-A", 9, 10)
        scene._live(b, "MIX-B", 10, 13)
        scene._member(a, "MIX-C", "CONTROL")
        second = scene._member(b, "MIX-D", "CONTROL")
        second.valid_from = scene.month.replace(day=8)
        second.save(update_fields=["valid_from"])
        roles, _, digest = shares.structure(cost, [])
        self.assertEqual({g["group"]: g["mode"] for g in roles}, {"HOST": "LIVE", "CONTROLLER": "MANUAL"})
        inputs = {
            "HOST": {"amount": "800"},
            "CONTROLLER": {"amount": "400", "projects": {str(a.pk): "300", str(b.pk): "100"}},
        }
        calculated = shares.calculate(cost, roles, {}, Decimal("1200"), inputs)
        self.assertEqual([p["amount"] for p in calculated["projects"]], ["500.00", "700.00"])
        batch = shares.save(cost, calculated, digest, [], None, "一小时与三小时，月中场控逐项核定", None)
        self.assertFalse(labor_basis_changed(batch))
        scene._live(a, "MIX-E", 14, 15)
        self.assertTrue(labor_basis_changed(batch))

    def test_paid_lines_lock_to_project_and_prior_count_version_is_preserved(self):
        class Basis:
            pass

        input_fixtures.PerformanceInputTests.setUpTestData.__func__(Basis)
        cost = seed_controller(Basis)
        original = review(cost, "CONTROLLER", [], *project_basis(cost, "CONTROLLER", []))
        first = save_count_share(
            cost,
            {
                "basis": original["basis"],
                "change_reason": "原场控单岗",
                "lines": [{"project_id": p.pk} for p in Basis.projects],
            },
            original,
            None,
        )
        ProjectMember.objects.create(
            project=Basis.projects[0],
            employee_id=cost.employee_id,
            role_code="CONTENT",
            valid_from=MONTH,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        specs, _, digest = shares.structure(cost, [])
        total, direct, common = shares.available(cost)
        self.assertEqual((total, common), (Decimal("7600"), Decimal("6000")))
        calculated = shares.calculate(
            cost, specs, direct, common, {"CONTENT": {"amount": "2000"}, "CONTROLLER": {"amount": "4000"}}
        )
        self.assertEqual(
            [(p["commission"], p["amount"]) for p in calculated["projects"]],
            [("1000.00", "5000.00"), ("600.00", "2600.00")],
        )
        batch = shares.save(cost, calculated, digest, [], first.pk, "新增内容岗位核定", None)
        self.assertEqual(batch.supersedes_id, first.pk)
        self.assertEqual(batch.sources.count(), 1)
        self.assertFalse(labor_basis_changed(batch))
        self.assertEqual(batch.source_cost_total, batch.allocated_total)
        self.assertEqual(
            shares.save(cost, calculated, digest, [], first.pk, "新增内容岗位核定", None).pk, batch.pk
        )
        for p, expected in zip(Basis.projects, ["5000", "2600"], strict=True):
            rows = get_confirmed_project_allocations(batch_id=batch.pk, project_id=p.pk, period_month=MONTH)
            self.assertEqual([r.allocated_amount for r in rows], [Decimal(expected)])

    def test_live_second_weights_use_largest_remainder_and_ordered_tie(self):
        rows = [{"id": 2, "weight": "60"}, {"id": 1, "weight": "60"}, {"id": 3, "weight": "180"}]
        self.assertEqual(
            shares.weighted(Decimal("0.03"), rows), {1: Decimal(".01"), 2: Decimal("0"), 3: Decimal(".02")}
        )


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ConcurrentMultiRoleTests(TransactionTestCase):
    def test_simultaneous_confirmations_charge_one_cost_once(self):
        catalog = get_catalog()
        admin = User.objects.create_superuser("multi_race_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        env = seed_multirole(admin, catalog)
        url = "/api/pm/labor-shares/multi-"
        base = {"cost_id": int(env["MBOSS_E2E_MULTI_COST_ID"]), "department_ids": []}
        clients = [Client(), Client()]
        for client in clients:
            sign_in(client, env["MBOSS_E2E_MULTI_USER"], env["MBOSS_E2E_MULTI_PASSWORD"])
        digest = clients[0].post(url + "basis/", base, content_type="application/json").json()["basis"]
        data = {
            **base,
            "basis": digest,
            "prior_batch_id": None,
            "reason": "同时确认同一原单",
            "roles": {"CONTENT": {"amount": "500.01"}, "CONTROLLER": {"amount": "700"}},
        }
        gate = Barrier(2)

        def confirm(client):
            close_old_connections()
            try:
                gate.wait(timeout=15)
                response = client.post(url + "confirm/", data, content_type="application/json")
                return response.status_code, response.json()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(confirm, clients)
        self.assertEqual(a, b)
        self.assertEqual(a[0], 200)
        self.assertEqual(LaborAllocationBatch.objects.filter(rule_version="WB-MULTI-V1").count(), 1)
