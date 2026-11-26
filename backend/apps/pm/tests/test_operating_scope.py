"""通过正常登录核对同室不同班、实际主播归因、部门子树和按动作隔离的字段授权。"""

from importlib import import_module
from urllib.parse import urlsplit
from django.apps import apps
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Employee
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.org.models import Department
from apps.pm.models import LiveSession, PerformanceAttribution, SessionMetric, Shift, ShiftParticipant
from apps.rbac.models import Resource, Role
from apps.rbac.services.authorization import (
    FieldRule,
    GrantRule,
    assign_role,
    create_role,
    replace_authorizations,
)
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.registry import get_catalog
from .operating_scope_data import seed_operating_scope


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class OperatingScopeTests(MonthlyRoiFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        seed = cls()
        seed.segment(1, "6000", "2000")
        seed.segment(2, "12000", "6000")
        cls.admin = User.objects.create_superuser("scope_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        cls.credentials = seed_operating_scope(seed, cls.admin, get_catalog())

    def signed(self, name):
        client = Client()
        self.assertEqual(
            sign_in(client, "scope_" + name, self.credentials["MBOSS_E2E_SCOPE_" + name.upper()]).status_code,
            200,
        )
        return client

    def ids(self, client, slug):
        result = client.get("/api/pm/" + slug + "/")
        self.assertEqual(result.status_code, 200, result.content)
        return {r["id"] for r in result.json()["results"]}

    def test_shift_query_enforces_related_scopes_and_date_range_before_pagination(self):
        endpoint = "/api/pm/shifts/"
        first, second, third = Shift.objects.filter(shift_key__startswith="SCOPE-").order_by("business_date")
        control = self.signed("control")
        manager = self.signed("manager")
        allowed = control.get(endpoint).json()["filter_fields"]
        self.assertCountEqual(allowed, ("business_date", "end_date", "status_code"))
        for key in ("employee_name", "project_name"):
            self.assertEqual(control.get(endpoint, {key: "甲"}).status_code, 403)
        self.assertEqual(control.get(endpoint, {"business_date": third.business_date}).json()["count"], 0)
        filters = {"employee_name": "场控甲", "project_name": self.room.project.name,
                   "business_date": first.business_date, "end_date": second.business_date,
                   "status_code": "PUBLISHED", "page_size": 1}
        response = manager.get(endpoint, filters)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(response.json()["results"][0]["project_name"], self.room.project.name)
        self.assertEqual(manager.get(endpoint, filters | {"page": 2}).json()["results"][0]["id"], second.pk)
        for changes in ({"employee_name": "场控乙"}, {"project_name": "不存在"}, {"status_code": "DRAFT"}):
            self.assertEqual(manager.get(endpoint, filters | changes).json()["count"], 0)
        for suffix in ("?end_date=2026-11-11", "?business_date=2026-11-31", "?status_code=UNKNOWN",
                       "?business_date=2026-11-04&end_date=2026-11-03", "?employee_name=a&employee_name=b"):
            self.assertEqual(manager.get(endpoint + suffix).status_code, 400)
        # 项目调出后经理仍能见到旧班次，但不能从项目名称与人员筛选反查已转出的项目。
        project = self.room.project
        project.department = Department.objects.get(code="SCOPE-SIBLING")
        project.save(update_fields=["department"])
        result = manager.get(endpoint, {"business_date": second.business_date}).json()["results"]
        self.assertEqual([row["id"] for row in result], [second.pk])
        self.assertNotIn("project_name", result[0])
        self.assertEqual(manager.get(endpoint, {"employee_name": "场控甲"}).json()["count"], 0)

    def test_restricted_name_field_prevents_employee_search_even_with_room_access(self):
        from .operating_scope_data import scope_account
        dept = self.room.project.department
        resources = ("pm.shift", "pm.project_room", "pm.project", "pm.member", "hr.employee")
        password = scope_account(self.admin, get_catalog(), "query_limited", dept, "DEPT", resources,
                                 hidden=("full_name",))
        self.assertEqual(sign_in(self.client, "scope_query_limited", password).status_code, 200)
        endpoint = "/api/pm/shifts/"
        fields = self.client.get(endpoint).json()["filter_fields"]
        self.assertIn("project_name", fields)
        self.assertNotIn("employee_name", fields)
        self.assertEqual(self.client.get(endpoint, {"employee_name": "甲"}).status_code, 403)

    def test_control_uses_planned_shift_without_actual_participation(self):
        client = self.signed("control")
        shifts = Shift.objects.filter(shift_key__in=("SCOPE-A", "SCOPE-B"))
        sessions = LiveSession.objects.filter(planned_shift__in=shifts)
        self.assertEqual(self.ids(client, "shifts"), set(shifts.values_list("pk", flat=True)))
        self.assertEqual(self.ids(client, "live-sessions"), set(sessions.values_list("pk", flat=True)))
        self.assertEqual(
            self.ids(client, "live-intervals"),
            set(SessionMetric.objects.filter(session__in=sessions).values_list("pk", flat=True)),
        )
        self.assertEqual(client.get("/api/pm/attributions/").status_code, 403)
        hidden = LiveSession.objects.get(planned_shift__shift_key="SCOPE-C")
        self.assertEqual(client.get(f"/api/pm/live-sessions/{hidden.pk}/").status_code, 403)
        self.assertEqual(client.get(f"/api/pm/live-sessions/{self.session.pk}/").status_code, 200)
        self.assertEqual(client.post(f"/api/pm/live-sessions/{self.session.pk}/confirm/").status_code, 403)
        own_issue = int(self.credentials["MBOSS_E2E_SCOPE_ISSUE_A"])
        other_issue = int(self.credentials["MBOSS_E2E_SCOPE_ISSUE_C"])
        self.assertEqual(self.ids(client, "violations"), {own_issue})
        self.assertEqual(client.get(f"/api/pm/violations/{other_issue}/").status_code, 403)
        # 改班撤掉该场控后，已有会话的详情和列表都重新判定。
        ShiftParticipant.objects.get(shift__shift_key="SCOPE-A", role_code="CONTROL").delete()
        self.assertEqual(client.get(f"/api/pm/live-sessions/{self.session.pk}/").status_code, 403)
        self.assertNotIn(self.session.pk, self.ids(client, "live-sessions"))
        self.assertEqual(client.get(f"/api/pm/violations/{own_issue}/").status_code, 403)
        self.assertEqual(self.ids(client, "violations"), set())

    def test_host_has_only_own_participation_and_personal_attribution(self):
        client = self.signed("host")
        owned = PerformanceAttribution.objects.filter(live_participant=self.participant)
        self.assertEqual(self.ids(client, "attributions"), set(owned.values_list("pk", flat=True)))
        self.assertEqual(self.ids(client, "participants"), {self.participant.pk})
        self.assertEqual(client.get("/api/pm/live-intervals/").status_code, 403)
        other = PerformanceAttribution.objects.exclude(live_participant=self.participant).get()
        self.assertEqual(client.get(f"/api/pm/attributions/{other.pk}/").status_code, 403)
        Employee.objects.filter(pk=self.host.employee_id).update(account=None)
        self.assertEqual(self.ids(client, "attributions"), set())

    def test_manager_covers_own_tree_but_not_other_departments(self):
        client = self.signed("manager")
        hidden = LiveSession.objects.get(session_key="SCOPE-OTHER")
        own = LiveSession.objects.get(session_key="SCOPE-ROOT")
        self.assertEqual(
            self.ids(client, "live-sessions"),
            set(LiveSession.objects.exclude(pk=hidden.pk).values_list("pk", flat=True)),
        )
        self.assertEqual(client.get(f"/api/pm/live-sessions/{own.pk}/").status_code, 200)
        self.assertEqual(client.get(f"/api/pm/live-sessions/{hidden.pk}/").status_code, 403)
        # 项目后来转出时，原来已确认的经营场次仍归当时的部门。
        source = self.room.project
        source.department = Department.objects.get(code="SCOPE-SIBLING")
        source.save(update_fields=["department"])
        self.assertIn(self.session.pk, self.ids(client, "live-sessions"))
        self.assertEqual(client.get(f"/api/pm/live-sessions/{self.session.pk}/").status_code, 200)

    def test_self_only_available_for_view_and_revocation_is_immediate(self):
        client = self.signed("control")
        catalog = get_catalog()
        role = Role.objects.get(code="scope_control")
        with self.assertRaises(PolicyDenied):
            replace_authorizations(
                actor=self.admin,
                catalog=catalog,
                role_id=role.pk,
                grants=(GrantRule("pm.live_session.action.confirm", "SELF"),),
            )
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=role.pk, menus=(), grants=())
        self.assertEqual(client.get("/api/pm/live-sessions/").status_code, 403)

    def test_finance_access_is_independent_of_operating_view(self):
        dept = self.room.project.department
        catalog = get_catalog()
        create_operator(
            admin=self.admin,
            catalog=catalog,
            username="scope_finance",
            password=PASSWORD,
            department=dept,
            department_ids=(dept.pk,),
            rights={"finance.income": "view"},
            menus=("finance.income",),
        )
        client = Client()
        self.assertEqual(sign_in(client, "scope_finance", PASSWORD).status_code, 200)
        self.assertEqual(client.get("/api/finance/income/").status_code, 200)
        self.assertEqual(client.get("/api/pm/live-sessions/").status_code, 403)
        for name in ("control", "host", "manager"):
            self.assertEqual(self.signed(name).get("/api/finance/income/").status_code, 403)

    def test_other_grants_do_not_extend_own_shift_amounts(self):
        client = self.signed("control")
        code = "pm.live_interval"
        catalog = get_catalog()
        extra = create_role(actor=self.admin, catalog=catalog, code="scope_status", name="部门只读状态")
        replace_authorizations(
            actor=self.admin,
            catalog=catalog,
            role_id=extra.pk,
            grants=(
                GrantRule(
                    code + ".action.view", "DEPT", fields=(FieldRule(code + ".field.status_code", "PLAIN"),)
                ),
            ),
        )
        actor = User.objects.get(username="scope_control")
        assign_role(actor=self.admin, catalog=catalog, role_id=extra.pk, user_id=actor.pk)
        peer = SessionMetric.objects.get(session__planned_shift__shift_key="SCOPE-C")
        other = client.get(f"/api/pm/live-intervals/{peer.pk}/").json()
        self.assertEqual(other["status_code"], "CONFIRMED")
        self.assertNotIn("gmv", other)
        mine = SessionMetric.objects.get(session__planned_shift__shift_key="SCOPE-B")
        self.assertEqual(client.get(f"/api/pm/live-intervals/{mine.pk}/").json()["gmv"], "820.000000")

    def test_existing_published_definitions_migrate_without_changing_grants(self):
        migration = import_module("apps.rbac.migrations.0005_pm_operating_self_scope")
        current = {}
        for key, old_key in migration.PREVIOUS.items():
            row = Resource.objects.get(code="pm." + key)
            current[row.pk] = row.definition
            previous = dict(row.definition)
            previous.pop("self_scope_view_only")
            previous.update(ownership_key=old_key, scopes=[s for s in previous["scopes"] if s != "SELF"])
            Resource.objects.filter(pk=row.pk).update(definition=previous)
        editor = connection.schema_editor()
        migration.apply(apps, editor)
        for row in Resource.objects.filter(pk__in=current):
            self.assertEqual(row.definition, current[row.pk])
        with self.assertRaises(IrreversibleError):
            migration.restore(apps, editor)

    def test_catalog_advertises_the_same_scope_options_as_writes_accept(self):
        self.assertEqual(sign_in(self.client, "scope_admin", PASSWORD).status_code, 200)
        url = "/api/rbac/permissions/?page_size=100"
        wanted = {}
        while url and len(wanted) < 2:
            parts = urlsplit(url)
            data = self.client.get(parts.path + "?" + parts.query).json()
            for item in data["results"]:
                if item["code"] in ("pm.live_session.action.view", "pm.live_session.action.confirm"):
                    wanted[item["key"]] = item["allowed_scopes"]
            url = data["next"]
        self.assertIn("SELF", wanted["view"])
        self.assertNotIn("SELF", wanted["confirm"])
