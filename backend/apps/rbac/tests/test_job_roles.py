"""岗位发布的纯净性、权限缺口、成员变更与事务隔离回归。"""

from io import StringIO
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.rbac.models import Grant, GrantField, Module, Role, RoleMenu, UserRole
from apps.rbac.services import authorization, job_provisioning
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import CatalogConflict, Ownership
from apps.rbac.services.job_provisioning import sync_job_roles
from apps.rbac.services.job_roles import CONTROL_ACTIONS, JOB_CODES, JOBS, SYSTEM_JOBS
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog


class CleanJobInstallTests(TestCase):
    """按首次部署顺序在空的业务库内执行管理命令。"""

    def test_install_before_first_account(self):
        self.assertFalse(User.objects.exists())
        self.assertFalse(Department.objects.exists())
        call_command("sync_modules", "--apply", stdout=StringIO())
        call_command("publish_workbench", "--apply", "--enable", stdout=StringIO())
        call_command("sync_job_roles", "--apply", stdout=StringIO())
        report = StringIO()
        call_command("sync_job_roles", stdout=report)
        self.assertIn("待新增 0，已一致 12，分配账号 0", report.getvalue())
        # 只统计岗位，不混入工作台全权角色。清单调整时须复核并同步发布说明。
        self.assertEqual(RoleMenu.objects.filter(role__code__in=JOB_CODES).count(), 131)
        self.assertEqual(Grant.objects.filter(role__code__in=JOB_CODES).count(), 500)
        self.assertEqual(GrantField.objects.filter(grant__role__code__in=JOB_CODES).count(), 7051)
        for model in (User, Department, UserRole):
            self.assertFalse(model.objects.exists())


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class JobRolesTests(TestCase):
    """所有账号只存在于随机测试库。"""

    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser("jobs_root", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        cls.department = Department.objects.create(name="甲部门", code="TEAM_A")
        cls.other = Department.objects.create(name="乙部门", code="TEAM_B")
        cls.member = User.objects.create_user("jobs_member", PASSWORD, department=cls.department, must_change_password=False)

    def setUp(self):
        self.catalog = get_catalog()

    def snapshot(self):
        """连同主键、时间戳和审计逐项比较，防止空跑重写数据。"""
        return [list(model.objects.order_by("pk").values_list()) for model in (
            User, Department, Module, UserRole, Role, Grant, GrantField, RoleMenu, AuditLog)]

    def test_preview_install_replay_and_repair_missing(self):
        self.assertEqual(len(JOB_CODES), 12)
        before = self.snapshot()
        call_command("sync_job_roles", stdout=StringIO())
        self.assertEqual(before, self.snapshot())
        call_command("sync_job_roles", "--apply", stdout=StringIO())
        after = self.snapshot()
        self.assertEqual(before[:4], after[:4])
        self.assertEqual(Role.objects.filter(is_builtin=True, is_protected=True, code__in=JOB_CODES).count(), 12)
        self.assertEqual(len(after[-1]), len(before[-1]) + 12)
        self.assertFalse(UserRole.objects.filter(role__code__in=JOB_CODES).exists())
        self.assertEqual(sync_job_roles(apply=True), ())
        self.assertEqual(after, self.snapshot())
        Role.objects.filter(code="job_tax").delete()
        self.assertEqual(sync_job_roles(apply=True), ("job_tax",))

    def test_existing_name_or_code_is_never_taken_over(self):
        for code, name in (("legacy", "出纳收付"), ("old", "  HR 人事 "), ("job_tax", "自定义税务")):
            role = Role.objects.create(code=code, name=name)
            UserRole.objects.create(role=role, user=self.member)
            before = self.snapshot()
            with self.assertRaises(CatalogConflict):
                sync_job_roles(apply=True)
            self.assertEqual(before, self.snapshot())
            UserRole.objects.filter(role=role).delete()
            role.delete()

    def test_atomic_failure_and_permission_drift(self):
        original = job_provisioning._insert
        def stop(job, menus, grants):
            if job.code == "job_manager":
                raise IntegrityError("写入中断")
            original(job, menus, grants)
        before = self.snapshot()
        with patch.object(job_provisioning, "_insert", stop), self.assertRaises(IntegrityError):
            sync_job_roles(apply=True)
        self.assertEqual(before, self.snapshot())
        sync_job_roles(apply=True)
        GrantField.objects.filter(grant__role__code="job_hr").first().delete()
        before = self.snapshot()
        with self.assertRaises(CatalogConflict):
            sync_job_roles(apply=True)
        self.assertEqual(before, self.snapshot())

    def grant(self, code):
        role = Role.objects.get(code=code)
        authorization.assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.member.pk)
        return role

    def test_upgrade_adds_three_system_roles_without_changing_existing_accounts_or_grants(self):
        with patch.object(job_provisioning, "JOBS", tuple(job for job in JOBS if not job.system)):
            self.assertEqual(len(sync_job_roles(apply=True)), 9)
        self.grant("job_hr")
        before = self.snapshot()
        expected = tuple(job.code for job in SYSTEM_JOBS)
        self.assertEqual(sync_job_roles(), expected)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(sync_job_roles(apply=True), expected)
        for old, new in zip(before, self.snapshot()):
            self.assertEqual(old, new[:len(old)])
        self.assertEqual(self.member.roles.get().code, "job_hr")
        with self.assertRaises(PermissionDenied):
            for_user(self.member).require_action("hr.department", "create")

    def test_system_roles_cover_their_module_with_only_read_dependencies_and_no_platform_access(self):
        sync_job_roles(apply=True)
        for job in SYSTEM_JOBS:
            role = self.grant(job.code)
            own = {key: spec for key, spec in self.catalog.resources.items() if key.startswith(job.system + ".")}
            self.assertEqual(set(role.rolemenu_set.values_list("permission__code", flat=True)),
                             {f"{key}.menu.{menu.key}" for key, spec in own.items() for menu in spec.menus})
            self.assertFalse(role.grants.exclude(scope="ALL").exists())
            self.assertEqual(set(role.grants.values_list("permission__resource__code", "permission__key")),
                             {(key, action.key) for key, spec in own.items() for action in spec.actions
                              if action.key not in CONTROL_ACTIONS.get(key, ())} |
                             {(item.resource, "view") for item in job.resources})
            self.assertFalse(GrantField.objects.filter(grant__role=role, can_write=True)
                             .exclude(permission__resource__code__in=own.keys()).exists())
            context = for_user(self.member)
            if job.system == "finance":
                self.assertEqual(sign_in(self.client, self.member.username).status_code, 200)
                report = self.client.get("/api/finance/company-reports/")
                self.assertEqual(report.status_code, 200)
                self.assertTrue(report.json()["can_generate"])
                self.client.logout()
            if job.system == "hr":
                states = context.read_fields("pm.month_result", "view", Ownership(department_id=self.other.pk))
                self.assertEqual((states["profit_amount"], states["labor_cost"]), ("PLAIN", "PLAIN"))
            for key in ("hr.department", "pm.project", "finance.invoice"):
                if key in own:
                    context.require_object(key, "create", Ownership(department_id=self.other.pk))
                else:
                    with self.assertRaises(PermissionDenied):
                        context.require_action(key, "create")
            for entry in ("rbac.role.assign", "infra.audit.view", "hr.employee.bind_account", "hr.department.delete"):
                with self.assertRaises(PermissionDenied):
                    context.require_action(*entry.rsplit(".", 1))
            authorization.assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.member.pk, remove=True)
        for job in SYSTEM_JOBS:
            self.grant(job.code)
        self.assertEqual(len(for_user(self.member).menus()), 57)
        self.assertFalse(self.member.is_superuser)
        with self.assertRaises(PermissionDenied):
            for_user(self.member).require_action("rbac.role", "assign")

    def test_full_hr_department_positions_and_suspension_after_relogin(self):
        sync_job_roles(apply=True)
        self.grant("job_full_hr")
        self.assertEqual(sign_in(self.client, self.member.username).status_code, 200)
        self.assertEqual(submit(self.client, "/api/hr/departments/",
                                {"name": "新部门", "parent_id": self.other.pk}).status_code, 204)
        self.assertEqual(submit(self.client, "/api/hr/positions/",
                                {"name": "岗位", "department_id": self.other.pk}).status_code, 204)
        self.client.logout()
        self.assertEqual(sign_in(self.client, self.member.username).status_code, 200)
        self.assertEqual(self.client.get("/api/hr/departments/").json()["count"], 3)
        self.assertEqual(self.client.get("/api/hr/positions/").json()["count"], 1)
        self.assertTrue(self.client.get("/api/hr/employees/").json()["capabilities"]["can_import"])
        self.assertTrue(self.client.get("/api/hr/attendance-months/").json()["preview_file"])
        Department.objects.filter(pk=self.department.pk).update(parent=self.other)
        for active, count in ((False, 0), (True, 15)):
            Department.objects.filter(pk=self.other.pk).update(is_active=active)
            self.assertEqual(len(self.client.get("/api/rbac/menus/").json()["menus"]), count)
            self.assertEqual(self.member.roles.get().code, "job_full_hr")

    def test_preset_is_assignable_but_not_editable_or_delegable(self):
        sync_job_roles(apply=True)
        role = self.grant("job_hr")
        target = dict(actor=self.root, catalog=self.catalog, role_id=role.pk)
        for method, values in (
            (authorization.update_role, {"changes": {"name": "重命名"}}),
            (authorization.set_role_protection, {"protected": False}),
            (authorization.replace_authorizations, {"grants": ()}),
        ):
            with self.assertRaises(PermissionDenied):
                method(**target, **values)
        with self.assertRaises(PermissionDenied):
            authorization.set_delegation(actor=self.root, catalog=self.catalog, manager_role_id=role.pk,
                target_role_id=Role.objects.get(code="job_host").pk, can_assign=True, can_edit=True)
        with self.assertRaises(PermissionDenied):
            authorization.assign_role(actor=self.member, catalog=self.catalog,
                role_id=Role.objects.get(code="job_payroll").pk, user_id=self.member.pk)
        self.assertEqual(sync_job_roles(apply=True), ())
        self.assertTrue(self.member.roles.filter(pk=role.pk).exists())
        authorization.change_role_members(**target, user_ids=[self.member.pk], operation="remove")
        self.assertFalse(self.member.roles.exists())

    def test_zero_business_grants_without_department_and_explicit_removal(self):
        sync_job_roles(apply=True)
        no_dept = User.objects.create_user("jobs_no_department", PASSWORD, must_change_password=False)
        job = Role.objects.get(code="job_accounting")
        actor = dict(actor=self.root, catalog=self.catalog)
        with self.assertRaises(ValidationError):
            authorization.replace_account_roles(**actor, user_id=no_dept.pk, role_ids=[job.pk], expected_role_ids=[])
        with self.assertRaises(ValidationError):
            authorization.assign_role(**actor, role_id=job.pk, user_id=no_dept.pk)
        with self.assertRaises(PermissionDenied):
            authorization.change_role_members(**actor, role_id=job.pk, user_ids=[no_dept.pk, self.member.pk], operation="add")
        self.assertFalse(UserRole.objects.filter(role=job).exists())

    def test_inactive_department_suspends_job_even_for_self_and_global_directories(self):
        sync_job_roles(apply=True)
        self.grant("job_control")
        self.grant("job_operations")
        context = for_user(self.member)
        self.assertTrue(context.menus())
        context.require_action("pm.room", "view")
        context.require_action("pm.self_gsv", "create")
        Department.objects.filter(pk=self.department.pk).update(is_active=False)
        self.assertFalse(context.menus())
        for resource, action in (("pm.room", "view"), ("pm.self_gsv", "create"), ("pm.project", "view")):
            with self.assertRaises(PermissionDenied):
                context.require_action(resource, action)
        with self.assertRaises(ValidationError):
            self.grant("job_hr")
        self.assertEqual(self.member.roles.count(), 2)

    def test_installed_name_reserved_and_stale_selection_cannot_overwrite(self):
        sync_job_roles(apply=True)
        actor = dict(actor=self.root, catalog=self.catalog)
        with self.assertRaises(ValidationError):
            authorization.create_role(**actor, code="other_role", name=" 主播 ")
        with self.assertRaises(PermissionDenied):
            authorization.create_role(**actor, code="JOB_HR", name="其他人事")
        current = self.grant("job_hr")
        with self.assertRaises(ValidationError):
            authorization.replace_account_roles(**actor, user_id=self.member.pk,
                role_ids=[Role.objects.get(code="job_payroll").pk], expected_role_ids=[])
        self.assertEqual(self.member.roles.get(), current)
        User.objects.filter(pk=self.member.pk).update(department=self.other)
        with self.assertRaises(ValidationError):
            authorization.replace_account_roles(**actor, user_id=self.member.pk,
                role_ids=[Role.objects.get(code="job_payroll").pk], expected_role_ids=[current.pk],
                expected_department_id=self.department.pk)
        self.assertEqual(self.member.roles.get(), current)

    def test_scope_and_sensitive_action_boundaries(self):
        sync_job_roles(apply=True)
        forbidden = {
            "job_host": ("pm.self_gsv.review", "pm.shift.create"),
            "job_control": ("pm.self_gsv.confirm_duty_gsv", "pm.shift.approve"),
            "job_operations": ("pm.shift.approve", "pm.self_gsv.confirm_duty_gsv", "pm.month_result.view",
                               "pm.project.register_brand_gsv", "pm.project.register_sales_expense"),
            "job_manager": ("pm.self_gsv.review", "hr.payroll.view"),
            "job_hr": ("hr.payroll_run.view", "hr.employee.bind_account", "hr.employee.withdraw_hire"),
            "job_accounting": ("finance.invoice.confirm", "finance.reimbursement.pay_line", "finance.company_report.view"),
            "job_payroll": ("hr.payroll_run.register_tax", "hr.commission_scheme.create"),
            "job_tax": ("hr.wage_standard.view", "hr.payroll_run.confirm_net"),
            "job_cashier": ("finance.reimbursement.finance_approve", "finance.invoice.create"),
        }
        for code, denied in forbidden.items():
            role = self.grant(code)
            context = for_user(self.member)
            for entry in (*denied, "rbac.role.assign", "infra.audit.view"):
                with self.assertRaises(PermissionDenied, msg=f"{code} {entry}"):
                    context.require_action(*entry.rsplit(".", 1))
            for row in role.grants.select_related("permission__resource"):
                if row.scope == "ALL":
                    self.assertIn(row.permission.resource.code, {"pm.client", "pm.room", "hr.commission_scheme"})
                    self.assertEqual(row.permission.key, "view")
                elif row.scope == "DEPT":
                    with self.assertRaises(PermissionDenied):
                        context.require_object(row.permission.resource.code, row.permission.key,
                                               Ownership(department_id=self.other.pk))
            authorization.assign_role(actor=self.root, catalog=self.catalog, role_id=role.pk, user_id=self.member.pk, remove=True)
        self.assertFalse(GrantField.objects.filter(grant__role__code="job_hr",
            permission__key__in=("identity_number", "account_id", "emergency_contact_phone")).exists())
