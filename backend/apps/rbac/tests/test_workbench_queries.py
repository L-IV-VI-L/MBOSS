"""工作台菜单与岗位字段查询，使用当前授权目录和同一账号复核查询开销。"""
import os
import secrets
from statistics import median
from time import perf_counter

from django.db import connection
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from apps.core.models import User
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog


class WorkbenchQueryTests(TransactionTestCase):
    def test_workbench_reads(self):
        catalog = get_catalog()
        synchronize_catalog(catalog)
        admin = User.objects.create_superuser("query_admin", secrets.token_urlsafe(32), must_change_password=False)
        user = User.objects.create_user("query_operator", must_change_password=False)
        role = create_role(actor=admin, catalog=catalog, code="query_reader", name="工作台联验")
        menus = []
        for module in ("hr", "pm", "finance"):
            set_module_enabled(module, True, actor=admin, catalog=catalog)
            codes = sorted(f"{code}.menu.{menu.key}" for code, spec in catalog.resources.items()
                           if code.startswith(module + ".") for menu in spec.menus)
            menus.extend(codes[:4])
        field = next(f for f in catalog.resources["hr.employee"].fields if f.needs_permission)
        rule = GrantRule("hr.employee.action.view", "ALL", fields=(FieldRule(f"hr.employee.field.{field.key}", "PLAIN"),))
        replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, grants=(rule,), menus=tuple(menus))
        assign_role(actor=admin, catalog=catalog, role_id=role.pk, user_id=user.pk)
        ctx = for_user(user, catalog=catalog)
        operations = {
            "menus": lambda: ctx.menus(),
            "fields": lambda: ctx.read_fields("hr.employee", "view", Ownership(owner_user_id=user.pk)),
        }
        self.assertEqual(set(menus), {m["code"] for m in operations["menus"]()})
        self.assertEqual(operations["fields"]()[field.key], "PLAIN")
        for name, read in operations.items():
            timings = []
            for _ in range(5):
                with CaptureQueriesContext(connection) as queries:
                    started = perf_counter()
                    read()
                    timings.append((perf_counter() - started) * 1000)
            if os.environ.get("MBOSS_PROFILE_WORKBENCH"):
                print(f"WORKBENCH {name} sql={len(queries)} median_ms={median(timings):.2f}", flush=True)
            self.assertLessEqual(len(queries), {"menus": 2, "fields": 4}[name])
        set_module_enabled("hr", False, actor=admin, catalog=catalog)
        self.assertEqual({m["code"] for m in ctx.menus()}, {code for code in menus if not code.startswith("hr.")})
