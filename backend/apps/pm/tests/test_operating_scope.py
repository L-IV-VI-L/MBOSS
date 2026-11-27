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

    def test_host_report_groups_before_paging_and_respects_historical_filters(self):
        from datetime import timedelta
        from apps.pm.models import LiveParticipant
        url = "/api/pm/host-report/"
        manager = self.signed("manager")
        params = {"start_date":"2026-11-03", "end_date":"2026-11-05"}
        # 同一主播重叠参播、未确认及过时版本各自单独入样，避免误加总。
        first = self.participant
        fields = dict(session=first.session, member=first.member, employee_id=first.employee_id, role_code="HOST",
                      joined_at=self.start + timedelta(minutes=15), left_at=self.end, duration_seconds=2700)
        old = LiveParticipant.objects.create(**fields, status_code="CONFIRMED", confirmed_at=self.end)
        LiveParticipant.objects.create(**{**fields, "joined_at":self.start+timedelta(minutes=30), "duration_seconds":1800},
            participant_key=old.participant_key, revision_no=2, supersedes=old, correction_reason="校准参与时段",
            status_code="CONFIRMED", confirmed_at=self.end)
        LiveParticipant.objects.create(**fields)
        response = manager.get(url, {**params, "page_size":1})
        self.assertEqual(response.status_code, 200, response.content)
        first_page = response.json()
        self.assertEqual(first_page["count"], 2)
        self.assertEqual((first_page["results"][0]["employee_name"], first_page["results"][0]["live_hours"],
                          first_page["results"][0]["segment_count"]), ("测试主播", "1.00", 2))
        second = manager.get(url, {**params, "page":2, "page_size":1}).json()["results"][0]
        self.assertEqual((second["employee_name"], second["live_hours"]), ("经营样例主播乙", "1.00"))
        project = self.room.project
        project.name = "改名后"
        project.department = Department.objects.get(code="SCOPE-SIBLING")
        project.save(update_fields=["name", "department"])
        query = {**params, "project_name":self.session.project_version.project_name_snapshot,
                 "department_name":self.session.project_version.department_name_snapshot,
                 "employee_name":"样例主播", "employment_type":"REGULAR"}
        self.assertEqual(manager.get(url, query).json()["results"], [second])
        self.assertEqual(manager.get(url, {**query, "employment_type":"PART_TIME"}).json()["count"], 0)
        self.assertEqual(manager.get(url, {**query, "end_date":"2026-11-04"}).json()["count"], 0)
        self.assertEqual(manager.get(url, {**params, "employee_id":second["employee_id"]}).json()["results"], [second])
        self.assertIn("no-store", response["Cache-Control"])
        for invalid in ({"end_date":"2026-10-01"}, {"start_date":"bad"}, {"employee_id":0},
                        {"employment_type":"UNKNOWN"}, {"extra":"x"}, {"employee_name":["a","b"]}):
            self.assertEqual(manager.get(url, {**params, **invalid}).status_code, 400)

    def test_host_report_uses_opening_business_day_and_current_session_revision(self):
        from datetime import timedelta
        from apps.pm.services.operations import (confirm_live_participant, confirm_live_session, record_live_participant,
                                                 record_live_session, revise_live_session)
        start = self.start.replace(day=10, hour=23, minute=30)
        end = start + timedelta(hours=1)
        session = confirm_live_session(record_live_session(project_room_id=self.room.pk, session_key="host-report-night",
            actual_start_at=start, actual_end_at=end, business_date=start.date()).pk)
        confirm_live_participant(record_live_participant(session_id=session.pk, member_id=self.participant.member_id,
            employee_id=self.host.employee_id, role_code="HOST", joined_at=start, left_at=end, performance_share="1").pk)
        client, url = self.signed("manager"), "/api/pm/host-report/"
        def report(day):
            return client.get(url, {"start_date":day.isoformat(), "end_date":day.isoformat()}).json()
        self.assertEqual(report(start.date())["results"][0]["live_hours"], "1.00")
        self.assertEqual(report(end.date())["count"], 0)
        replacement = revise_live_session(session.pk, actual_start_at=start, actual_end_at=end,
                                          business_date=end.date(), correction_reason="重新确认归属日")
        self.assertEqual(report(start.date())["count"], 1)
        confirm_live_session(replacement.pk)
        self.assertEqual(report(start.date())["count"], 0)
        self.assertEqual(report(end.date())["count"], 0)
        confirm_live_participant(record_live_participant(session_id=replacement.pk, member_id=self.participant.member_id,
            employee_id=self.host.employee_id, role_code="HOST", joined_at=start, left_at=end, performance_share="1").pk)
        self.assertEqual(report(end.date())["results"][0]["live_hours"], "1.00")

    def test_report_historical_job_and_two_people_with_the_same_name(self):
        from datetime import date
        from apps.hr.models import Employment
        from apps.hr.services.employment import AssignmentDetails, transfer_assignment
        from apps.pm.models import LiveParticipant
        manager = self.signed("manager")
        dept = self.room.project.department
        person = Employee.objects.get(full_name="经营样例主播乙")
        job = Employment.objects.get(employee=person)
        Employee.objects.filter(pk=person.pk).update(full_name="测试主播")
        transfer_assignment(employment_id=job.pk, effective_on=date(2026, 11, 4),
                            assignment=AssignmentDetails(dept.pk, "主播", "PART_TIME"))
        transfer_assignment(employment_id=job.pk, effective_on=date(2026, 11, 6),
                            assignment=AssignmentDetails(dept.pk, "主播", "INTERN"))
        # 同一位主播在旁支项目的真实参播既不计入段数，也不暴露项目名。
        outside = LiveSession.objects.get(pk=self.credentials["MBOSS_E2E_SCOPE_OUTSIDE_SESSION"])
        LiveParticipant.objects.create(session=outside, employee_id=person.pk, role_code="HOST", joined_at=self.start,
                                      left_at=self.end, duration_seconds=3600, status_code="CONFIRMED", confirmed_at=self.end)
        url = "/api/pm/host-report/"
        params = {"start_date":"2026-11-01", "end_date":"2026-11-30", "employee_name":"测试主播"}
        matched = manager.get(url, params).json()["results"]
        self.assertCountEqual([item["employee_id"] for item in matched], [self.host.employee_id, person.pk])
        part = manager.get(url, {**params, "employment_type":"PART_TIME"}).json()["results"]
        self.assertEqual([(item["employee_id"], item["segment_count"], item["live_hours"], item["employment_type"])
                          for item in part], [(person.pk, 1, "1.00", "兼职")])
        self.assertEqual(manager.get(url, {**params, "employment_type":"INTERN"}).json()["count"], 0)
        self.assertEqual(manager.get(url, {**params, "project_name":outside.project_version.project_name_snapshot}).json()["count"], 0)

    def test_host_report_intersects_source_rights_and_clears_after_unbinding(self):
        from .operating_scope_data import scope_account
        url, params = "/api/pm/host-report/", {"start_date":"2026-11-01", "end_date":"2026-11-30"}
        client = self.signed("host")
        response = client.get(url, params)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"][0]["employee_id"], self.host.employee_id)
        self.assertNotIn("employee_name", result["filter_fields"])
        self.assertNotIn("employee_name", result["results"][0])
        self.assertEqual(client.get(url, {**params, "employee_name":"测试主播"}).status_code, 403)
        Employee.objects.filter(pk=self.host.employee_id).update(account=None)
        self.assertEqual(client.get(url, params).json()["count"], 0)
        for code, resources, hidden in (("report_only", ("pm.host_report",), ()),
                                        ("report_hidden", ("pm.host_report","pm.participant"), ("joined_at",))):
            pw = scope_account(self.admin, get_catalog(), code, self.room.project.department, "DEPT", resources, hidden=hidden)
            self.assertEqual(sign_in(client, "scope_"+code, pw).status_code, 200)
            self.assertEqual(client.get(url, params).status_code, 403)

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
