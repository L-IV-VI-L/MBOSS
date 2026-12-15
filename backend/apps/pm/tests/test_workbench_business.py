"""在正式 Session、生产路由和统一授权路径下验证人事到排班的完整写入链路。"""

from dataclasses import replace
from datetime import timedelta
import json

from django.test import Client as HttpClient, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.org.models import Department
from apps.pm.models import MonthlyMetric, MonthResult, Project, ProjectMember, ProjectVersion, Shift
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class WorkbenchBusinessTests(TestCase):
    def setUp(self):
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog)
        self.admin = User.objects.create_superuser("workbench_admin", PASSWORD, must_change_password=False)
        for module in ("hr", "pm", "finance", "rbac"):
            set_module_enabled(module, True, actor=self.admin, catalog=self.catalog)
        self.dept = Department.objects.create(code="operations", name="运营部门")
        self.other = Department.objects.create(code="other", name="其他部门")
        self.user = User.objects.create_user("workbench_staff", PASSWORD, department=self.dept, must_change_password=False)
        self.role = create_role(actor=self.admin, catalog=self.catalog, code="business_staff", name="业务操作",
                                protected=getattr(self, "protected_role", False))
        assign_role(actor=self.admin, catalog=self.catalog, role_id=self.role.pk, user_id=self.user.pk)
        self.client = HttpClient(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.user.username).status_code, 200)

    def rules(self, grants=(), menus=()):
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=self.role.pk, grants=tuple(grants), menus=tuple(menus))

    def post(self, path, data, key="workbench-submission"):
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return self.client.post(path, json.dumps(data), content_type="application/json",
                                HTTP_X_CSRFTOKEN=token, HTTP_IDEMPOTENCY_KEY=key)

    def test_shift_history_limit_matches_creation_and_available_actions(self):
        """同一业务日在第三天仍能补排，第四天保留查询但禁止新增、改时和取消。"""
        from datetime import date
        from unittest.mock import patch

        project, _, create, first, _, current, _, _, employee = self.opening_data()
        host = {"room_id": project["room_ids"][0], "employee_id": employee, "role_code": "HOST"}
        create("pm/projects", {**project, "room_staff": [host]})
        path = "/api/pm/shifts/"
        body = {
            "project_room_id": first("pm/project-rooms")["id"], "host_id": employee,
            "shift_code": "A", "business_date": current, "planned_start_at": current+"T09:00:00+08:00",
            "planned_end_at": current+"T10:00:00+08:00",
        }
        # 仅推进排班规则的业务时钟，人员和项目仍完整覆盖本次试排。
        with patch("apps.pm.services.scheduling.timezone", wraps=timezone) as clock:
            clock.localdate.return_value = date.fromisoformat(current) + timedelta(days=3)
            self.assertEqual(self.post(path, body, key="history-three").status_code, 204)
            original = first("pm/shifts")
            self.assertTrue({"edit", "cancel"}.issubset(original["actions"]))
            clock.localdate.return_value += timedelta(days=1)
            old = first("pm/shifts")
            self.assertEqual(old["id"], original["id"])
            self.assertTrue({"edit", "cancel"}.isdisjoint(old.get("actions", [])))
            other = {**body, "shift_code": "B", "planned_start_at": current+"T11:00:00+08:00",
                     "planned_end_at": current+"T12:00:00+08:00"}
            self.assertEqual(self.post(path, other, key="history-four").status_code, 400)
            for action in ("edit", "cancel"):
                change = {"base_revision_no": 1, "change_reason": "迟交修订"}
                if action == "edit":
                    change.update(planned_start_at=body["planned_start_at"], planned_end_at=other["planned_end_at"])
                self.assertEqual(self.post(f"{path}{old['id']}/{action}/", change).status_code, 400)
            self.assertEqual(Shift.objects.get().changes.count(), 1)

            # 第三天已申请的回改若到第四天仍未处理，不能再通过，但仍须允许驳回。
            clock.localdate.return_value -= timedelta(days=1)
            url = f"{path}{old['id']}/"
            self.assertEqual(self.post(url+"cancel/", {"base_revision_no": 1, "change_reason": "临时停播"}).status_code, 204)
            pending = first("pm/shifts")
            self.assertTrue({"approve", "reject"}.issubset(pending["actions"]))
            clock.localdate.return_value += timedelta(days=1)
            expired = first("pm/shifts")
            self.assertNotIn("approve", expired["actions"])
            self.assertIn("reject", expired["actions"])
            decision = {"pending_change_id": pending["pending_change_id"], "review_note": "已超期"}
            self.assertEqual(self.post(url+"approve/", decision).status_code, 400)
            self.assertEqual(self.post(url+"reject/", decision).status_code, 204)

    def test_menu_only_scope_field_and_revoke_in_one_session(self):
        menu = "hr.department.menu.manage"
        endpoint = "/api/hr/departments/"
        self.rules(menus=(menu,))
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        view = GrantRule("hr.department.action.view", "DEPT")
        create = GrantRule("hr.department.action.create", "DEPT", fields=tuple(
            FieldRule(f"hr.department.field.{f}", "HIDDEN", True) for f in ("name", "parent_id")
        ))
        self.rules((view, create), (menu,))
        response = self.client.get(endpoint)
        self.assertEqual(response.json()["count"], 1)
        self.assertEqual(response.json()["results"], [{"id": self.dept.pk}])
        self.assertEqual(self.client.get(endpoint + "?name=hidden").status_code, 400)
        for parent in (self.dept.pk, self.other.pk):
            response = self.post(endpoint, {"name":"越权", "code":"blocked", "parent_id":parent})
            self.assertEqual(response.status_code, 403)
        self.assertFalse(Department.objects.filter(code="blocked").exists())
        self.rules()
        self.assertEqual(self.client.get(endpoint).status_code, 403)

    def test_frozen_release_crew_checks_all_departments_and_legacy_source_gaps(self):
        """旧快照缺任职部门只有全范围才可识人；跨部门的冻结任职必须都可读。"""
        from apps.pm.schedule_release_api import published_crew
        from apps.rbac.services.declarations import Ownership
        from apps.rbac.services.policy import for_user
        grants = []
        for code in ("pm.project", "pm.member", "pm.project_room", "pm.shift", "hr.employee"):
            fields = tuple(FieldRule(f"{code}.field.{field.key}", "PLAIN") for field in self.catalog.resources[code].fields
                           if field.needs_permission and not field.is_sensitive)
            grants.append(GrantRule(code+".action.view", "ALL", fields=fields))
        person = {"employee_id":17, "role_code":"HOST", "member_id":4, "employee_name":"发布当时姓名"}
        one = {"employee_id":17, "role_code":"HOST", "member_id":4, "department_id":self.dept.pk}
        mixed = {**one, "assignments":[{"department_id":self.dept.pk},{"department_id":self.other.pk}]}
        original = {"participants":[person]}
        owner = Ownership(department_id=self.dept.pk)

        def read(proof=None):
            snap = original if proof is None else {**original,"staffing_review":{"participants":[proof]}}
            return published_crew(for_user(self.user), owner, snap)

        self.rules(grants)
        self.assertEqual(read(), [{"host_id":17, "full_name":"发布当时姓名"}])
        self.rules([replace(g,scope="CUSTOM",departments=(self.dept.pk,)) if g.action=="hr.employee.action.view" else g for g in grants])
        self.assertEqual(read(one), [{"host_id":17, "full_name":"发布当时姓名"}])
        self.assertEqual(read(), [])
        self.assertEqual(read(mixed), [])

    def opening_data(self):
        # 普通账号持有显式授权，用同一登录会话跨系统操作。
        grants = []
        resources = ("hr.department", "hr.position", "hr.employee", "pm.client", "pm.project", "pm.room",
                     "pm.project_room", "pm.member", "pm.shift", "pm.schedule_release", "pm.reading", "pm.month_metric", "pm.month_result",
                     "finance.receivable", "finance.receipt")
        for code in resources:
            spec = self.catalog.resources[code]
            for action in spec.actions:
                # 普通岗位夹具只申请可授予其角色的动作，敏感原单的办理另测。
                if action.is_sensitive and not self.role.is_protected:
                    continue
                fields = tuple(FieldRule(f"{code}.field.{f.key}", "PLAIN", action.allows_write and f.writable)
                               for f in spec.fields if f.needs_permission and (self.role.is_protected or not f.is_sensitive))
                grants.append(GrantRule(f"{code}.action.{action.key}", "ALL", fields=fields))
        self.rules(grants)
        month = timezone.localdate().replace(day=1)
        current = timezone.localdate().isoformat()

        def create(url, data):
            response = self.post("/api/" + url + "/", data, key=url.replace("/", "-"))
            self.assertEqual(response.status_code, 204, response.content)
            return response

        def first(url):
            response = self.client.get("/api/" + url + "/")
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()["results"][0]

        create("hr/departments", {"code":"one", "name":"运营一部", "parent_id":self.dept.pk})
        dept = Department.objects.get(code="one").pk
        create("hr/positions", {"code":"anchor", "name":"主播", "department_id":dept})
        position = first("hr/positions")["id"]
        create("hr/employees", {"full_name":"测试主播", "department_id":dept, "position_id":position,
                                "employment_type_code":"REGULAR", "hired_on":month.isoformat()})
        employee = first("hr/employees")["employee_id"]
        create("pm/clients", {"name":"测试客户"})
        create("pm/rooms", {"room_code":"1", "name":"一号直播间"})
        project = {"name":"测试品牌", "department_id":dept, "client_id":first("pm/clients")["id"],
                   "room_ids":[first("pm/rooms")["id"]], "leader_id":employee, "host_ids":[employee],
                   "starts_on":month.isoformat(), "target_month":month.isoformat(), "target_gsv":"10000",
                   "target_settlement":"1000", "target_roi":"2", "base_service_fee":"50", "commission_rate":"0.1"}
        return project, grants, create, first, month, current, dept, position, employee

    def test_room_assignment_is_atomic_scoped_and_replay_safe(self):
        project, grants, create, first, _, current, dept, _, employee = self.opening_data()
        room = project["room_ids"][0]
        create("pm/rooms", {"room_code": "2", "name": "二号直播间"})
        other = self.client.get("/api/pm/rooms/").json()["results"][1]["id"]
        host = {"room_id": room, "employee_id": employee, "role_code": "HOST"}
        path = "/api/pm/projects/"
        for rows in ([host, host], [{**host, "room_id": other}], [{**host, "role_code": "PROJECT_LEAD"}], None):
            self.assertEqual(self.post(path, {**project, "room_staff": rows}).status_code, 400)
        self.rules([rule for rule in grants if rule.action != "pm.member.action.create"])
        self.assertEqual(self.post(path, {**project, "room_staff": [host]}).status_code, 403)
        self.assertNotIn(dept, self.client.get(path).json()["capabilities"].get("room_staff_departments", []))
        self.assertFalse(Project.objects.exists())
        self.rules([replace(rule, scope="DEPT") if rule.action=="hr.department.action.view" else rule for rule in grants])
        self.assertNotIn(self.other.pk, self.client.get(path).json()["capabilities"]["room_staff_departments"])
        self.rules(grants)
        self.assertIn(dept, self.client.get(path).json()["capabilities"]["room_staff_departments"])
        data = {**project, "room_ids": [room, other], "room_staff": [
            host, {**host, "room_id": other, "role_code": "CONTROL"}]}
        url = create("pm/projects", data)["Location"]
        create("pm/projects", data)
        self.assertEqual(Project.objects.count(), 1)
        detail = self.client.get(url).json()
        self.assertTrue(detail["can_choose_employee"])
        links = {link["room_id"]: link["id"] for link in detail["rooms"]}
        members = [row for row in detail["members"] if row["project_room_id"]]
        self.assertCountEqual([(m["project_room_id"], m["role_code"]) for m in members],
                              [(links[room], "HOST"), (links[other], "CONTROL")])
        self.assertTrue(all(row["can_end"] for row in members))
        query = {"business_date": current, "planned_start_at": current+"T10:00:00+08:00",
                 "planned_end_at": current+"T11:00:00+08:00", "project_room_id": links[room]}
        options = "/api/pm/shifts/host-options/"
        self.assertEqual(self.client.get(options, query).json()["count"], 1)
        empty = self.client.get(options, {**query, "project_room_id": links[other]}).json()
        self.assertEqual(empty["count"], 0)
        self.assertTrue(empty["can_bind"])
        self.rules([rule for rule in grants if rule.action not in ("pm.member.action.create", "pm.member.action.end")])
        self.assertNotIn("can_bind", self.client.get(options, query).json())
        self.assertFalse(any(row.get("can_end") for row in self.client.get(url).json()["members"]))

    def test_shift_binding_rechecks_overnight_employment_and_permissions_before_writing(self):
        from apps.hr.models import Employment
        from apps.hr.services.employment import leave_employment
        from apps.infra.models import AuditLog

        project, grants, create, first, _, current, _, _, employee = self.opening_data()
        create("pm/projects", project)
        room = first("pm/project-rooms")["id"]
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        query = {"project_room_id": room, "business_date": current, "field": "control_id",
                 "planned_start_at": current+"T23:00:00+08:00", "planned_end_at": tomorrow+"T00:01:00+08:00"}
        options, bind = "/api/pm/shifts/host-options/", "/api/pm/shifts/bind-member/"
        candidates = {**query, "for_binding": "1"}
        body = {**query, "employee_id": employee}
        self.assertEqual(self.client.get(options, query).json()["count"], 0)
        self.assertEqual(self.client.get(options, candidates).json()["results"][0]["employee_id"], employee)
        for action in ("pm.member.action.create", "pm.shift.action.create"):
            self.rules([grant for grant in grants if grant.action != action])
            self.assertEqual(self.client.get(options, candidates).status_code, 403)
            self.assertEqual(self.post(bind, body).status_code, 403)
        self.rules([replace(g, fields=tuple(f for f in g.fields if f.code != "pm.shift.field.host_id"))
                    if g.action=="pm.shift.action.create" else g for g in grants])
        self.assertEqual(self.client.get(options, candidates).status_code, 403)
        self.assertEqual(self.post(bind, body).status_code, 403)
        self.rules([replace(g, scope="DEPT") if g.action=="hr.employee.action.view" else g for g in grants])
        self.assertEqual(self.client.get(options, candidates).json()["count"], 0)
        self.assertEqual(self.post(bind, body).status_code, 403)
        self.rules(grants)
        # 候选加载后，HR 补录了最后在职日。跨零点一分钟的班次不能留下无效成员。
        leave_employment(employment_id=Employment.objects.get(employee_id=employee).pk, left_on=timezone.localdate())
        self.assertEqual(self.client.get(options, candidates).json()["count"], 0)
        self.assertEqual(self.post(bind, body).status_code, 409)
        links = ProjectMember.objects.filter(project_room_id=room)
        self.assertFalse(links.exists())
        midnight = {**body, "planned_end_at": tomorrow+"T00:00:00+08:00"}
        self.assertEqual(self.post(bind, {**midnight, "valid_from": current}).status_code, 400)
        self.assertEqual(self.post(bind, midnight).status_code, 204)
        member = links.get()
        self.assertEqual((member.role_code, member.employee_id, member.valid_from.isoformat()), ("CONTROL", employee, current))
        self.assertTrue(AuditLog.objects.filter(actor=self.user, action="policy.write",
            resource_code="pm.member.action.create", target_id=str(member.pk)).exists())
        valid = {**query, "planned_end_at": midnight["planned_end_at"]}
        self.assertEqual(self.client.get(options, valid).json()["count"], 1)
        self.assertEqual(self.client.get(options, {**valid, "for_binding": "1"}).json()["count"], 0)
        self.assertEqual(self.post(bind, midnight).status_code, 409)
        self.assertEqual(links.count(), 1)

    def test_shift_binding_requires_visibility_of_each_overnight_assignment(self):
        from apps.hr.models import Employment
        from apps.hr.services.employment import AssignmentDetails, transfer_assignment

        project, grants, create, first, _, current, dept, _, employee = self.opening_data()
        create("pm/projects", project)
        room = first("pm/project-rooms")["id"]
        tomorrow = timezone.localdate() + timedelta(days=1)
        transfer_assignment(employment_id=Employment.objects.get(employee_id=employee).pk, effective_on=tomorrow,
                            assignment=AssignmentDetails(self.other.pk, "新主播", "REGULAR"))
        query = {"project_room_id": room, "business_date": current, "field": "host_id",
                 "planned_start_at": current+"T23:00:00+08:00", "planned_end_at": tomorrow.isoformat()+"T01:00:00+08:00"}
        options, bind = "/api/pm/shifts/host-options/", "/api/pm/shifts/bind-member/"
        body = {**query, "employee_id": employee}
        self.rules([replace(g, scope="CUSTOM", departments=(dept,)) if g.action=="hr.employee.action.view" else g
                    for g in grants])
        self.assertEqual(self.client.get(options, {**query, "for_binding": "1"}).json()["count"], 0)
        self.assertEqual(self.post(bind, body).status_code, 403)
        self.assertFalse(ProjectMember.objects.filter(project_room_id=room).exists())
        self.rules(grants)
        self.assertEqual(self.client.get(options, {**query, "for_binding": "1"}).json()["count"], 1)
        self.assertEqual(self.post(bind, body).status_code, 204)
        self.assertEqual(self.client.get(options, query).json()["count"], 1)

    def test_shift_options_exclude_conflicts_across_rooms_and_roles_without_exposing_other_shifts(self):
        from apps.pm.services.scheduling import revise_shift

        project, grants, create, _, _, current, _, _, employee = self.opening_data()
        create("pm/rooms", {"room_code": "2", "name": "二号直播间"})
        rooms = [row["id"] for row in self.client.get("/api/pm/rooms/").json()["results"]]
        create("pm/projects", {**project, "room_ids": rooms, "room_staff": [
            {"room_id": rooms[0], "employee_id": employee, "role_code": "HOST"},
            {"room_id": rooms[1], "employee_id": employee, "role_code": "HOST"},
            {"room_id": rooms[1], "employee_id": employee, "role_code": "CONTROL"}]})
        links = {row["room_id"]: row["id"] for row in self.client.get("/api/pm/project-rooms/").json()["results"]}
        query = {"project_room_id": links[rooms[0]], "business_date": current,
                 "planned_start_at": current+"T10:00:00+08:00", "planned_end_at": current+"T11:00:00+08:00"}
        options = "/api/pm/shifts/host-options/"
        create("pm/shifts", {**query, "shift_code": "A", "host_id": employee})
        self.rules([g for g in grants if g.action != "pm.shift.action.view"])
        self.assertEqual(self.client.get(options, query).json()["count"], 0)
        other = {**query, "project_room_id": links[rooms[1]], "planned_end_at": current+"T12:00:00+08:00"}
        self.assertEqual(self.client.get(options, {**other, "field": "control_id"}).json()["count"], 0)
        self.assertEqual(self.client.get(options, {**query, "field": "control_id", "for_binding": "1"}).json()["count"], 0)
        self.assertEqual(self.post("/api/pm/shifts/bind-member/", {**query, "field": "control_id",
                                                                  "employee_id": employee}).status_code, 409)
        adjacent = {**other, "field": "control_id", "planned_start_at": query["planned_end_at"]}
        self.assertEqual(self.client.get(options, adjacent).json()["count"], 1)
        for key, data in (("person", other), ("room", query)):
            response = self.post("/api/pm/shifts/", {**data, "shift_code": "B", "host_id": employee}, key=key)
            self.assertEqual(response.status_code, 409, response.content)
            self.assertEqual(response.json()["code"], "state_conflict")
            self.assertNotIn("测试主播", response.content.decode())
        revise_shift(shift_id=Shift.objects.get().pk, base_revision_no=1, cancel=True, reason="撤销测试班次")
        self.assertEqual(self.client.get(options, query).json()["count"], 1)

    def test_hire_create_project_assign_room_role_and_schedule(self):
        project, grants, create, first, month, current, dept, position, employee = self.opening_data()
        for change in ({"leader_id": None}, {"host_ids": []}, {"host_ids": [employee] * 6},
                       {"commission_amount": "50"}, {"opening_status": "ENDED"}):
            denied = self.post("/api/pm/projects/", project | change, key="invalid-project")
            self.assertEqual(denied.status_code, 400, denied.content)
        self.assertFalse(Project.objects.exists())
        project["assessment_note"] = "按本月三项目标考核"
        project_url = create("pm/projects", project)["Location"]
        create("pm/projects", project)
        self.assertEqual(Project.objects.count(), 1)
        room = first("pm/project-rooms")["id"]
        create("pm/members", {"project_room_id":room, "employee_id":employee, "valid_from":current, "role_code":"HOST"})
        detail = self.client.get(project_url).json()
        self.assertEqual(detail["project"]["client_name"], "测试客户")
        self.assertEqual(detail["project"]["assessment_note"], project["assessment_note"])
        self.assertEqual(detail["project"]["target_month"], month.isoformat())
        self.assertEqual(detail["rooms"][0]["room_name"], "一号直播间")
        self.assertCountEqual([(r["employee_name"], r["role_code"], r["project_room_id"]) for r in detail["members"]],
            [("测试主播", "PROJECT_LEAD", None), ("测试主播", "HOST", None), ("测试主播", "HOST", room)])
        self.assertFalse(detail["plan_fields"])
        shift = {"project_room_id":room, "shift_code":"A", "business_date":current, "host_id":employee,
                 "planned_start_at":current+"T10:00:00+08:00", "planned_end_at":current+"T12:00:00+08:00"}
        # 确认班次跨到午夜的最后占用日，过零点一分钟已超出末日角色关系。
        tomorrow = timezone.localdate() + timedelta(days=1)
        host = ProjectMember.objects.get(project_room_id=room, employee_id=employee, role_code="HOST")
        host.valid_to = tomorrow
        host.save(update_fields=["valid_to"])
        options = "/api/pm/shifts/host-options/"
        query = {key:shift[key] for key in ("project_room_id","business_date","planned_start_at","planned_end_at")}
        available = self.client.get(options,{**query,"planned_end_at":tomorrow.isoformat()+"T00:00:00+08:00"})
        self.assertEqual(available.status_code,200,available.content)
        self.assertEqual([item["employee_id"] for item in available.json()["results"]],[employee])
        unavailable = self.client.get(options,{**query,"planned_end_at":tomorrow.isoformat()+"T00:01:00+08:00"})
        self.assertEqual(unavailable.status_code, 200, unavailable.content)
        self.assertEqual(unavailable.json()["count"], 0)
        expired = {**shift, "planned_end_at": tomorrow.isoformat()+"T00:01:00+08:00"}
        self.assertEqual(self.post("/api/pm/shifts/", expired).status_code, 403)
        self.assertFalse(Shift.objects.exists())
        self.assertEqual(self.client.get(options,{**query,"project_room_id":"0"}).status_code,400)
        create("pm/shifts", shift)
        self.assertEqual(first("pm/shifts")["project_room_id"], room)
        self.assertEqual(Shift.objects.get().created_by_id, self.user.pk)

        # 两步选择按项目读取与创建范围相交，房间名另查字典字段权限。
        project_options = "/api/pm/shifts/project-options/"
        room_options = f"/api/pm/shifts/projects/{host.project_id}/room-options/"
        selected_project, = self.client.get(project_options).json()["results"]
        self.assertEqual((selected_project["id"], selected_project["name"]), (host.project_id, project["name"]))
        selected_room, = self.client.get(room_options).json()["results"]
        self.assertEqual((selected_room["id"], selected_room["room_name"]), (room, "一号直播间"))
        self.assertEqual(self.client.get(project_options+"?undeclared=1").status_code, 400)
        self.assertEqual(self.client.get(room_options+"?page_size=101").status_code, 400)
        self.rules([grant for grant in grants if grant.action != "pm.room.action.view"])
        self.assertNotIn("room_name", self.client.get(room_options).json()["results"][0])
        self.rules([replace(grant, fields=tuple(field for field in grant.fields if field.code != "pm.shift.field.host_id"))
                    if grant.action == "pm.shift.action.create" else grant for grant in grants])
        self.assertEqual(self.client.get(project_options).json()["count"], 0)
        self.assertEqual(self.client.get(room_options).status_code, 403)
        self.rules([replace(grant, scope="DEPT") if grant.action=="pm.project_room.action.view" else grant for grant in grants])
        self.assertEqual(self.client.get(room_options).json()["count"], 0)
        for restricted_action in ("pm.project.action.view", "pm.shift.action.create"):
            self.rules([replace(grant, scope="DEPT") if grant.action==restricted_action else grant for grant in grants])
            self.assertEqual(self.client.get(project_options).json()["count"], 0)
            self.assertEqual(self.client.get(room_options).status_code, 403)
            self.assertEqual(self.client.get("/api/pm/shifts/projects/999999/room-options/").status_code, 403)
        self.rules([grant for grant in grants if grant.action != "pm.shift.action.create"])
        self.assertEqual(self.client.get(project_options).status_code, 403)
        self.rules(grants)

        # 第二名主播和场控各按本房间的有效角色选择。重复请求使用同一班次。
        from apps.hr.services.employment import AssignmentDetails, hire_employee
        from apps.pm.services.operations import record_project_member
        crew = {}
        for role, name in (("HOST", "同场主播"), ("CONTROL", "当班场控")):
            job = hire_employee(full_name=name, hired_on=month,
                assignment=AssignmentDetails(dept, employment_type_code="REGULAR", position_id=position))
            crew[role] = job.employee_id
            record_project_member(project_id=host.project_id, project_room_id=room, employee_id=job.employee_id,
                                  role_code=role, valid_from=month)
        controls = self.client.get(options, {**query, "field": "control_id"})
        self.assertEqual([row["employee_id"] for row in controls.json()["results"]], [crew["CONTROL"]])
        group = {**shift, "shift_code": "B", "planned_start_at": current+"T13:00:00+08:00",
                 "planned_end_at": current+"T15:00:00+08:00", "second_host_id": crew["HOST"],
                 "control_id": crew["CONTROL"], "host_share_percent": "40", "second_host_share_percent": "60"}
        for changes, status in (({"control_id": crew["HOST"]},403), ({"second_host_id": employee},400),
                                ({"second_host_share_percent":"61"},400), ({"host_share_percent":"9"},400)):
            self.assertEqual(self.post("/api/pm/shifts/", group | changes, key="invalid-crew").status_code, status)
        for _ in range(2):
            accepted = self.post("/api/pm/shifts/", group, key="two-hosts")
            self.assertEqual(accepted.status_code, 204, accepted.content)
        double = Shift.objects.get(shift_code="B")
        self.assertEqual(double.participants.count(), 3)
        detail = self.client.get(f"/api/pm/shifts/{double.pk}/").json()
        actual = next(s["rows"] for s in detail["sections"] if s["title"] == "计划参与人员")
        self.assertEqual([r["full_name"] for r in actual], ["测试主播", "同场主播", "当班场控"])
        self.assertEqual((actual[0]["host_share_percent"], actual[1]["second_host_share_percent"]), ("40","60"))
        for name, count in (("测试主播", 2), ("同场主播", 1), ("当班场控", 1), ("主播", 2)):
            listed = self.client.get("/api/pm/shifts/", {"employee_name": name, "project_name": "测试品牌"})
            self.assertEqual(listed.status_code, 200, listed.content)
            self.assertEqual(listed.json()["count"], count)
        # 第二班延长到次日零点之后，第一名主播的成员关系不能覆盖整个计划。
        Shift.objects.filter(pk=double.pk).update(planned_end_at=double.planned_end_at + timedelta(days=1))
        self.assertEqual(self.client.get("/api/pm/shifts/", {"employee_name": "测试主播"}).json()["count"], 1)
        Shift.objects.filter(pk=double.pk).update(planned_end_at=double.planned_end_at)

        # 同一真实账号从可见班次核对版本，发布后改班，旧快照保持原结束时刻。
        endpoint = "/api/pm/schedule-releases/"
        params = {"project_id": double.project_room.project_id, "date_from": current, "date_to": current}
        self.assertEqual(self.client.get(endpoint + "options/", {**params, "date_to": (timezone.localdate()+timedelta(days=7)).isoformat()}).status_code, 400)
        choices = self.client.get(endpoint + "options/", params)
        self.assertEqual(choices.status_code, 200, choices.content)
        candidates = {row["id"]: row for row in choices.json()["results"]}
        self.assertEqual(candidates[double.pk]["base_revision_no"], 1)
        self.assertEqual(candidates[double.pk]["release_crew"], actual)
        selected = {"id": double.pk, "revision_no": 1}
        data = {**params, "shift_revisions": [selected]}
        self.assertEqual(self.post(endpoint, data | {"shift_revisions": [selected, selected]}, key="bad-release").status_code, 400)
        for _ in range(2):
            response = self.post(endpoint, data, key="workbench-release")
            self.assertEqual(response.status_code, 204, response.content)
        listed = self.client.get(endpoint).json()["results"]
        self.assertEqual(len(listed), 1)
        detail_url = endpoint + str(listed[0]["id"]) + "/"
        original = self.client.get(detail_url).json()["sections"][0]["rows"][0]
        self.assertEqual(original["base_revision_no"], 1)
        self.assertEqual(original["release_crew"], actual)
        # 名字更正后首次发布保留原名，再次发布应采用新名称。
        from apps.hr.models import Employee
        Employee.objects.filter(pk=crew["CONTROL"]).update(full_name="改名后的场控")
        changed_choices = self.client.get(detail_url+"options/", params).json()["results"]
        self.assertEqual(next(s for s in changed_choices if s["id"]==double.pk)["release_crew"][-1]["full_name"], "改名后的场控")
        change = {"base_revision_no": 1, "planned_start_at": group["planned_start_at"],
                  "planned_end_at": current+"T16:00:00+08:00", "change_reason": "增加一个小时"}
        self.assertEqual(self.post(f"/api/pm/shifts/{double.pk}/edit/", change).status_code, 204)
        change_payload = {"date_from":current,"date_to":current,"shift_revisions":[selected]}
        self.assertEqual(self.post(detail_url+"republish/",change_payload).status_code,400)
        change_payload["shift_revisions"] = [{"id":double.pk, "revision_no":2}]
        for _ in range(2):
            response = self.post(detail_url+"republish/",change_payload)
            self.assertEqual(response.status_code,204,response.content)
        latest, older = self.client.get(endpoint).json()["results"]
        self.assertEqual((latest["revision_no"],older["revision_no"]), (2,1))
        self.assertNotIn("republish",older["actions"])
        self.assertEqual(self.client.get(detail_url).json()["sections"][0]["rows"][0],original)
        revised = self.client.get(endpoint+str(latest["id"])+"/").json()["sections"][0]["rows"][0]
        self.assertEqual(revised["base_revision_no"],2)
        self.assertEqual(revised["release_crew"][-1]["full_name"], "改名后的场控")
        # 撤下第一名主播和第二位份额，余下人员保持原位置。撤下 HR 姓名仍可按获准编号核对。
        hidden = {"pm.shift.field.host_id", "pm.shift.field.second_host_share_percent", "hr.employee.field.full_name"}
        self.rules([replace(g, fields=tuple(f for f in g.fields if f.code not in hidden)) for g in grants])
        limited = self.client.get(detail_url).json()["sections"][0]["rows"][0]
        limited_now = next(s for s in self.client.get(endpoint+"options/",params).json()["results"] if s["id"]==double.pk)
        expected = [{"second_host_id":crew["HOST"]}, {"control_id":crew["CONTROL"]}]
        self.assertEqual(limited["release_crew"], expected)
        self.assertEqual(limited_now["release_crew"], expected)
        self.rules([g for g in grants if g.action != "pm.member.action.view"])
        self.assertNotIn("release_crew", self.client.get(detail_url).json()["sections"][0]["rows"][0])
        self.assertNotIn("release_crew", self.client.get(endpoint+"options/",params).json()["results"][0])
        self.rules(grants)
        self.assertNotEqual(revised["planned_end_at"],original["planned_end_at"])
        # 收回班次版本的明文权限后，旧页面既不能取候选，也不能提交已记住的修订编号。
        self.rules([replace(grant, fields=tuple(f for f in grant.fields if f.code != "pm.shift.field.base_revision_no"))
                    if grant.action == "pm.shift.action.view" else grant for grant in grants])
        self.assertEqual(self.client.get(endpoint+"options/",params).status_code,403)
        self.assertEqual(self.post(endpoint,{**params,"shift_revisions":change_payload["shift_revisions"]},key="hidden-version").status_code,403)
        redacted = self.client.get(detail_url).json()["sections"][0]["rows"][0]
        self.assertNotIn("base_revision_no",redacted)
        self.rules([replace(grant,scope="CUSTOM",departments=(self.other.pk,))
                    if grant.action.startswith("pm.schedule_release.action.") else grant for grant in grants])
        self.assertEqual(self.client.get(endpoint).json()["count"],0)
        self.assertEqual(self.client.get(detail_url).status_code,403)
        self.assertEqual(self.client.get(endpoint+"options/",params).status_code,403)
        self.rules(grants)

        reading = {"project_room_id":room, "business_date":current, "captured_at":current+"T12:00:00+08:00", "gmv":"1234.56"}
        create("pm/readings", reading)
        create("pm/readings", reading)
        recorded = first("pm/readings")
        self.assertEqual(recorded["gmv"], "1234.560000")
        self.assertCountEqual(recorded["actions"], ["confirm", "edit", "void"])
        confirm = f"/api/pm/readings/{recorded['id']}/confirm/"
        self.assertEqual(self.post(confirm, {"gmv":"0"}).status_code, 400)
        self.assertEqual(self.post(confirm, {}).status_code, 204)
        self.assertEqual(first("pm/readings")["actions"], ["revise"])
        self.assertEqual(first("pm/readings")["status_code"], "CONFIRMED")

        project = Project.objects.get()
        create("finance/receivables", {"request_key":"ar-brand", "project_id":project.pk, "receivable_no":"AR-001",
                                       "source_record_key":"CONTRACT-001", "amount":"1000.00", "recognized_on":current,
                                       "due_on":current})
        ar_id = first("finance/receivables")["id"]
        create(f"finance/receivables/{ar_id}/confirm", {})
        create("finance/receipts", {"request_key":"cash-brand", "project_id":project.pk, "financial_record_key":"CASH-001",
                                    "collection_amount":"300.00", "business_period_month":month.isoformat(),
                                    "settlement_period_month":month.isoformat(), "occurred_at":current+"T09:00"})
        receipt_id = first("finance/receipts")["id"]
        create(f"finance/receipts/{receipt_id}/confirm", {})
        create(f"finance/receivables/{ar_id}/allocate", {"request_key":"alloc-brand", "amount":"300.00",
                                                          "effective_on":current, "receipt_id":receipt_id})
        self.assertEqual(first("finance/receivables")["balance"], "700.00")

        version = ProjectVersion.objects.get(project=project)
        base = dict(project=project, project_version=version, period_month=month)
        confirmed = dict(status_code="CONFIRMED", confirmed_at=timezone.now())
        metric = dict(**base, total_gmv="99.01", final_gsv="85", live_duration_seconds=100, input_manifest={})
        metric1 = MonthlyMetric.objects.create(**metric, **confirmed)
        MonthlyMetric.objects.create(**metric, revision_no=2, supersedes=metric1, status_code="DRAFT")
        closing = dict(**base, result_basis_code="CONFIRMED", selected_income_amount="99", total_cost="10",
                       profit_amount="89", calculation_snapshot={"inputs":{}})
        result1 = MonthResult.objects.create(**closing, **confirmed)
        result2 = MonthResult.objects.create(**closing, **confirmed, revision_no=2, supersedes=result1)
        MonthResult.objects.create(**closing, revision_no=3, supersedes=result2, status_code="DRAFT")

        # 月结归属采用实际项目版本。部门调动之后，原部门仍可查其历史月结。
        Project.objects.filter(pk=project.pk).update(department=self.other)
        self.assertEqual(first("pm/month-results")["id"], result2.pk)
        # 筛选依据来自被确认月报的项目版本，当前项目已调离原部门。
        metric_url = "/api/pm/monthly-metrics/"
        month_key = month.strftime("%Y-%m")
        filters = {"project_name": version.project_name_snapshot, "department_name": version.department_name_snapshot,
                   "period_month": month_key, "end_month": month_key}
        answer = self.client.get(metric_url, filters).json()
        self.assertCountEqual(answer["filter_fields"], filters)
        self.assertEqual(answer["gmv_page_total"], "99.010000")
        matched, = answer["results"]
        self.assertEqual((matched["id"], matched["project_name"], matched["department_name"], matched["total_gmv"]),
                         (metric1.pk, version.project_name_snapshot, version.department_name_snapshot, "99.010000"))
        self.assertEqual(self.client.get(metric_url, {**filters, "project_name":"不存在的项目"}).json()["count"], 0)
        self.assertEqual(self.client.get(metric_url, {"end_month":month_key}).status_code, 400)
        self.assertEqual(self.client.get(metric_url, {"period_month":"2026-13"}).status_code, 400)
        rules = []
        for code, field, state in (("month_metric", "total_gmv", "PLAIN"), ("month_result", "profit_amount", "MASKED")):
            rules.append(GrantRule(f"pm.{code}.action.view", "DEPT_AND_CHILD",
                                   fields=(FieldRule(f"pm.{code}.field.{field}", state, False),)))
        rules.append(GrantRule("pm.reading.action.view", "DEPT_AND_CHILD"))
        self.rules(rules)
        self.assertEqual(first("pm/monthly-metrics"), {"id":metric1.pk, "total_gmv":"99.010000"})
        self.assertEqual(self.client.get(metric_url).json()["filter_fields"], [])
        for key, value in filters.items():
            self.assertEqual(self.client.get(metric_url, {key:value}).status_code, 403)
        self.assertEqual(first("pm/month-results"), {"id":result2.pk, "profit_amount":"***"})
        MonthlyMetric.objects.filter(pk=metric1.pk).update(live_fact_invalidated_at=timezone.now())
        self.assertEqual(first("pm/monthly-metrics"), {"id":metric1.pk, "total_gmv":None})
        self.assertNotIn("gmv_page_total", self.client.get(metric_url).json())
        self.assertEqual(self.client.get("/api/pm/readings/").json()["count"], 0)
        self.assertEqual(self.post(confirm, {}).status_code, 403)
        self.rules((GrantRule("pm.month_result.action.view", "DEPT"),))
        self.assertEqual(self.client.get("/api/pm/month-results/").json()["count"], 0)

        # 同一普通账号仅能按有明文权的字段筛选，候选的姓名也独立裁剪。
        needed = {"pm.shift.action.create", "pm.member.action.view", "pm.project_room.action.view", "pm.project.action.view"}
        common = [grant for grant in grants if grant.action in needed]
        person_view = next(grant for grant in grants if grant.action == "hr.employee.action.view")
        anonymous = replace(person_view, fields=tuple(field for field in person_view.fields
                                                      if field.code != "hr.employee.field.full_name"))
        self.rules([*common, anonymous])
        # 已排班人员在其他时段仍可选，姓名继续按字段授权裁剪。
        query = {**query, "planned_start_at": current+"T08:00:00+08:00", "planned_end_at": current+"T10:00:00+08:00"}
        choices = self.client.get(options, query)
        self.assertEqual(choices.status_code, 200, choices.content)
        self.assertCountEqual([item["employee_id"] for item in choices.json()["results"]], [employee, crew["HOST"]])
        for choice in choices.json()["results"]:
            self.assertNotIn("full_name", choice)
        no_control_field = [
            replace(grant, fields=tuple(field for field in grant.fields if field.code != "pm.shift.field.control_id"))
            if grant.action == "pm.shift.action.create" else grant for grant in common
        ]
        self.rules([*no_control_field, anonymous])
        self.assertEqual(self.client.get(options, query | {"field":"control_id"}).status_code, 403)
        self.assertEqual(self.post("/api/pm/shifts/", group, key="hidden-control-field").status_code, 403)
        self.rules([*common, replace(anonymous, scope="DEPT")])
        self.assertEqual(self.client.get(options, query).json()["count"], 0)
        self.rules([*common, replace(anonymous, fields=tuple(field for field in anonymous.fields
                                                             if field.code != "hr.employee.field.left_on"))])
        self.assertEqual(self.client.get(options, query).status_code, 403)
