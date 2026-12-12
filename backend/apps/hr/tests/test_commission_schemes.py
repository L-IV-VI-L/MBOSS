"""独立方案与项目人员选择的权限和写入边界。"""

from uuid import uuid4
from django.test import Client, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog
from apps.hr.models import CommissionScheme, ProjectSchemeOption, PersonalSchemeChoice, Position
from apps.hr.tests import test_performance_inputs as fx
from apps.hr.services.commission_schemes import normalize_rule
from django.core.exceptions import ValidationError


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CommissionSchemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fx.PerformanceInputTests.setUpTestData.__func__(cls)

    def setUp(self):
        self.admin = User.objects.create_superuser(
            "scheme_admin", PASSWORD, must_change_password=False
        )
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, self.admin.username)
        self.api = "/api/hr/performance-schemes/"
        self.data = {
            "plan_name": "个人方案",
            "basis": "NET_PROFIT",
            "rule": {"kind": "RANK", "rates": ["5", "2.50"]},
            "manual_adjustment": True,
        }

    def test_owner_edits_unbound_template_then_archives_without_resurrection(self):
        url = submit(self.client, self.api, self.data)["Location"]
        row = self.client.get(url).json()
        self.assertTrue(row["can_modify"])
        changes = self.data | {"revision": row["revision"], "plan_name": "修订方案"}
        self.assertEqual(submit(self.client, url+"update/", changes | {"basis": "ROI"}).status_code, 400)
        self.assertEqual(submit(self.client, url+"update/", changes).status_code, 204)
        self.assertEqual(submit(self.client, url+"update/", changes).status_code, 409)
        edited = self.client.get(url).json()
        self.assertEqual((edited["id"], edited["revision"], edited["plan_name"]), (row["id"], 2, "修订方案"))
        self.assertEqual(submit(self.client, url+"archive/", {"revision": 1}).status_code, 409)
        self.assertEqual(submit(self.client, url+"archive/", {"revision": 2}).status_code, 204)
        self.assertFalse(CommissionScheme.objects.get(pk=row["id"]).plan.is_active)
        self.assertEqual(self.client.get(self.api).json()["results"], [])
        self.assertEqual(self.client.get(url).status_code, 403)
        bind = f"/api/hr/scheme-bindings/{self.projects[0].pk}/"
        self.assertEqual(submit(self.client, bind, {"scheme_id": row["id"], "audience": "PROJECT"}).status_code, 403)

    def test_template_maintenance_requires_full_rule_read_permission(self):
        dept = self.projects[0].department
        writer = create_operator(admin=self.admin, catalog=self.catalog, username="partial_writer", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={"hr.commission_scheme": "view create"}, menus=(),
            read_fields={"hr.commission_scheme": ("id", "plan_name", "basis", "manual_adjustment")})
        account = Client(enforce_csrf_checks=True)
        sign_in(account, writer.username)
        url = submit(account, self.api, self.data)["Location"]
        row = account.get(url).json()
        self.assertNotIn("can_modify", row)
        self.assertNotIn("revision", row)
        self.assertEqual(submit(account, url+"update/", self.data | {"revision": 1}).status_code, 403)
        self.assertEqual(submit(account, url+"archive/", {"revision": 1}).status_code, 403)

    def test_template_maintenance_requires_author_and_no_references(self):
        url = submit(self.client, self.api, self.data)["Location"]
        row = self.client.get(url).json()
        other = User.objects.create_superuser("other_editor", PASSWORD, must_change_password=False)
        client = Client(enforce_csrf_checks=True)
        sign_in(client, other.username)
        self.assertNotIn("revision", client.get(url).json())
        def verify_locked(account, status):
            self.assertEqual(submit(account, url+"update/", self.data | {"revision": 1}).status_code, status)
            self.assertEqual(submit(account, url+"archive/", {"revision": 1}).status_code, status)
        verify_locked(client, 403)
        bind = f"/api/hr/scheme-bindings/{self.projects[0].pk}/"
        self.assertEqual(submit(self.client, bind, {"scheme_id": row["id"], "audience": "PROJECT"}).status_code, 204)
        self.assertFalse(self.client.get(url).json()["can_modify"])
        verify_locked(self.client, 409)

    def test_independent_library_and_invalid_percent(self):
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        self.assertEqual(ProjectSchemeOption.objects.count(), 0)
        self.assertEqual(PersonalSchemeChoice.objects.count(), 0)
        self.assertEqual(
            self.client.get(self.api).json()["results"][0]["rule"], self.data["rule"]
        )
        for rule in (
            {"kind": "EQUAL", "rate": "100.1"},
            {"kind": "RANK", "rates": []},
            {"kind": "ROI", "rate": "1"},
        ):
            with self.assertRaises(ValidationError):
                normalize_rule(rule)
        self.assertEqual(
            submit(self.client, self.api, self.data | {"basis": "ROI"}).status_code, 400
        )
        self.assertEqual(CommissionScheme.objects.count(), 1)

    def test_personal_gate_survives_library_copy_and_formal_publication(self):
        from apps.hr.services.custom_commission_rules import save_draft, publish_rule
        from apps.hr.services.performance import trial_plan_version

        config = {"inputs": [{"source": "PERSONAL_GSV", "key": "gsv"}],
                  "gsv_gate": {"operator": "GT", "amount": "200000"},
                  "calculation": {"type": "PERCENT_OF", "input": "gsv", "percent": "1"},
                  "distribution": {"mode": "INDEPENDENT"}}
        for month, operator, at_limit in [("2026-10", "GT", "0.00"), ("2026-11", "GTE", "2000.00")]:
            config["gsv_gate"]["operator"] = operator
            rule = {"kind": "FORMULA", "configuration": config, "role": "HOST", "sample_inputs": {"gsv": "250000"}}
            saved = submit(self.client, self.api, self.data | {"basis": "FORMULA", "rule": rule})
            self.assertEqual(saved.status_code, 204, saved.content)
            copy = self.client.get(saved["Location"]).json()["rule"]
            self.assertEqual(copy, rule)
            project = self.projects[0]
            draft = save_draft(project_id=project.pk, actor_id=None, data={
                "role_code": copy["role"], "name": "门槛提成", "effective_month": month,
                "sample_inputs": copy["sample_inputs"], "configuration": copy["configuration"]})
            version = publish_rule(project_id=project.pk, rule_id=draft.pk, revision=draft.revision, actor_id=None).plan_version_id
            for gsv, expected in [("199999.99", "0.00"), ("200000", at_limit), ("250000", "2500.00")]:
                preview = submit(self.client, self.api+"trial/", {"basis":"FORMULA", "rule":copy, "sample_inputs":{"gsv":gsv},
                    "recipients":[{"id":1,"rank":1,"weight":"1"}]})
                self.assertEqual(preview.status_code, 200, preview.content)
                self.assertEqual(preview.json()["amount"], expected)
                self.assertEqual(format(trial_plan_version(version_id=version, inputs={"personal_gsv": gsv}), ".2f"), expected)

    def test_reusable_calculations_and_trial_boundaries(self):
        """建档、复制读取与试算共用规则；上下限相等时按经办人选定的端点选档。"""
        bands = [{"upper": "200000", "percent": "0.4"}, {"upper": None, "percent": "1.2"}]
        whole = {"kind": "WHOLE", "bands": [bands[0] | {"inclusive": True}, bands[1]]}
        cases = [
            ("FIXED_AMOUNT", {"kind": "FIXED", "amount": "0"}, {}, "0.00"),
            ("LIVE_HOURS", {"kind": "HOURLY", "amount": "100"}, {"base": "0.75"}, "75.00"),
            ("NET_SETTLEMENT", {"kind": "PERCENT_OF", "rate": "0.025"}, {"base": "10000"}, "2.50"),
            ("GSV", {"kind": "PROGRESSIVE", "bands": bands}, {"base": "250000"}, "1400.00"),
            ("GSV", whole, {"base": "250000"}, "3000.00"),
            ("GSV", whole, {"base": "200000"}, "800.00"),
            ("GSV", whole | {"bands": [bands[0] | {"inclusive": False}, bands[1]]}, {"base": "200000"}, "2400.00"),
        ]
        for basis, rule, sample, expected in cases:
            with self.subTest(rule=rule, sample=sample):
                data = {"basis": basis, "rule": rule}
                trial = submit(self.client, self.api+"trial/", data | {"sample_inputs": sample})
                self.assertEqual(trial.status_code, 200, trial.content)
                self.assertEqual(trial.json()["amount"], expected)
                response = submit(self.client, self.api, self.data | data)
                self.assertEqual(response.status_code, 204, response.content)
                detail = self.client.get(response["Location"]).json()
                self.assertEqual(detail["rule"], rule)
                self.assertIn("type", detail["calculation"])
        self.assertEqual(CommissionScheme.objects.count(), len(cases))
        self.assertFalse(PersonalSchemeChoice.objects.exists())
        # 原三类模板也可在同一个窗口试算。平分时逐人落分后应能回加到整池。
        position = Position.objects.create(department=self.projects[0].department, code="TRIAL", name="试算岗位")
        for rule, extra, expected in [
            ({"kind":"EQUAL", "rate":"10"}, {"count":3}, "10.00"),
            ({"kind":"RANK", "rates":["2","0.5"]}, {"rank":2}, "0.50"),
            ({"kind":"POSITION", "position_id":position.pk, "rate":"1.25"}, {}, "1.25"),
        ]:
            payload = {"rule":rule, "basis":"GSV", "sample_inputs":{"base":"100"}, **extra}
            response = submit(self.client, self.api+"trial/", payload)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["amount"], expected)
            if rule["kind"] == "EQUAL":
                self.assertEqual(response.json()["shares"], [{"count":2,"amount":"3.33"},{"count":1,"amount":"3.34"}])
        for basis, rule in [
            ("GSV", {"kind": "HOURLY", "amount": "100"}),
            ("FIXED_AMOUNT", {"kind": "FIXED", "amount": "-1"}),
            ("GSV", {"kind": "PROGRESSIVE", "bands": [bands[0], bands[0], bands[1]]}),
        ]:
            self.assertEqual(submit(self.client, self.api, self.data | {"rule":rule, "basis":basis}).status_code, 400)

    def test_created_location_identifies_exact_scheme_and_respects_read_grants(self):
        """同名的新方案有独立位置，同键重送定位原单，只写账号不领取位置。"""
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        first = submit(self.client, self.api, self.data)
        self.assertEqual(first.status_code, 204)
        self.assertEqual(submit(self.client, self.api, self.data)["Location"], first["Location"])
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        second = submit(self.client, self.api, self.data | {"rule": {"kind":"EQUAL", "rate":"2.5"}})
        self.assertNotEqual(first["Location"], second["Location"])
        for response, kind in ((first, "RANK"), (second, "EQUAL")):
            detail = self.client.get(response["Location"])
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["rule"]["kind"], kind)
            self.assertEqual(response["Location"], f'{self.api}{detail.json()["id"]}/')
        dept = self.projects[0].department
        writer = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_write", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={"hr.commission_scheme":"create"}, menus=())
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, writer.username)
        saved = submit(self.client, self.api, self.data)
        self.assertEqual(saved.status_code, 204)
        self.assertNotIn("Location", saved)
        self.assertEqual(self.client.get(first["Location"]).status_code, 403)

    def test_hr_project_selector_checks_department_fields_and_current_grants(self):
        """只有方案菜单的 HR 仍可软关联本部门；同名项目也依编号裁剪后分页。"""
        from apps.org.models import Department
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import replace_authorizations
        own, outside = self.projects
        outside.department = Department.objects.create(code="OUT", name="其他部门")
        outside.name = own.name
        outside.save(update_fields=["department", "name"])
        dept = own.department
        rights = {"hr.commission_scheme":"view create", "hr.scheme_choice":"view create", "pm.project":"view"}
        user = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_link", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights=rights, menus=("hr.commission_scheme",),
            read_fields={"pm.project":("name",)})
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, user.username)
        options = self.api+"project-options/"
        self.assertTrue(self.client.get(self.api).json()["capabilities"]["can_choose_project"])
        result = self.client.get(options, {"page_size":1}).json()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"], [{"id":own.pk, "name":own.name}])
        saved = submit(self.client, self.api, self.data)
        scheme_id = self.client.get(saved["Location"]).json()["id"]
        payload = {"scheme_id":scheme_id, "audience":"PROJECT"}
        self.assertEqual(submit(self.client, f"/api/hr/scheme-bindings/{outside.pk}/", payload).status_code, 403)
        self.assertEqual(submit(self.client, f"/api/hr/scheme-bindings/{own.pk}/", payload).status_code, 204)
        self.assertFalse(PersonalSchemeChoice.objects.exists())
        role = Role.objects.get(code=user.username)
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=())
        self.assertEqual(self.client.get(options).status_code, 403)
        self.assertEqual(self.client.get(saved["Location"]).status_code, 403)

    def test_scheme_projects_use_saved_links_and_current_read_scope_before_pagination(self):
        """从同名方案回查正确项目；纯查看账号无需办理权，调部门后重新限定可见条数。"""
        from apps.org.models import Department
        from apps.rbac.models import Role
        from apps.rbac.services.authorization import replace_authorizations

        first, second = self.projects
        second.name = first.name
        second.save(update_fields=["name"])
        scheme = self.client.get(submit(self.client, self.api, self.data)["Location"]).json()["id"]
        other = self.client.get(submit(self.client, self.api, self.data)["Location"]).json()["id"]
        for project in (first, second):
            payload = {"scheme_id":scheme, "audience":"PROJECT"}
            self.assertEqual(submit(self.client, f"/api/hr/scheme-bindings/{project.pk}/", payload).status_code, 204)
        dept = first.department
        viewer = create_operator(admin=self.admin, catalog=self.catalog, username="linked_reader", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), menus=("hr.commission_scheme",),
            rights={"hr.commission_scheme":"view", "hr.scheme_choice":"view", "pm.project":"view"},
            read_fields={"hr.commission_scheme":{"plan_name"}, "pm.project":{"name"},
                         "hr.scheme_choice":{"project_id","scheme_id"}})
        sign_in(self.client, viewer.username)
        caps = self.client.get(self.api).json()["capabilities"]
        self.assertTrue(caps["can_view_linked_projects"])
        self.assertFalse(caps["can_choose_project"])
        url = f"{self.api}{scheme}/linked-projects/"
        for page, project in enumerate((first, second), 1):
            response = self.client.get(url, {"page_size":1, "page":page})
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response.json()["results"], [{"id":project.pk, "name":project.name}])
            self.assertEqual(response.json()["count"], 2)
        self.assertEqual(self.client.get(f"{self.api}{other}/linked-projects/").json()["count"], 0)
        second.department = Department.objects.create(code="LINK-OUT", name="外部")
        second.save(update_fields=["department"])
        self.assertEqual(self.client.get(url).json()["results"], [{"id":first.pk, "name":first.name}])
        self.assertEqual(self.client.get(url+"?page=1&page=2").status_code, 400)
        self.assertFalse(PersonalSchemeChoice.objects.exists())
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=Role.objects.get(code=viewer.username).pk, grants=())
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_scheme_projects_require_names_and_both_link_identifiers(self):
        dept = self.projects[0].department
        scheme = self.client.get(submit(self.client, self.api, self.data)["Location"]).json()["id"]
        url = f"{self.api}{scheme}/linked-projects/"
        for index, fields in enumerate(({"pm.project":set()}, {"hr.scheme_choice":{"scheme_id"}},
                                        {"hr.scheme_choice":{"project_id"}}, {"hr.commission_scheme":set()})):
            user = create_operator(admin=self.admin, catalog=self.catalog, username=f"link_hidden_{index}", password=PASSWORD,
                department=dept, department_ids=(dept.pk,), menus=("hr.commission_scheme",), read_fields=fields,
                rights={"hr.commission_scheme":"view", "hr.scheme_choice":"view", "pm.project":"view"})
            sign_in(self.client, user.username)
            self.assertFalse(self.client.get(self.api).json()["capabilities"]["can_view_linked_projects"])
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_soft_link_is_repeatable_and_invalid_member_does_not_change_it(self):
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        scheme = CommissionScheme.objects.get()
        project = self.managed_members[0].project
        path = f"/api/hr/scheme-bindings/{project.pk}/"
        data = {"scheme_id": scheme.pk, "audience": "PROJECT"}
        for _ in range(2):
            self.assertEqual(submit(self.client, path, data).status_code, 204)
        self.assertEqual(ProjectSchemeOption.objects.count(), 1)
        self.assertEqual(self.client.get(path).json()["choices"], [])
        self.assertEqual(
            submit(
                self.client,
                path,
                data | {"audience": "PERSON", "employee_id": 99999999},
            ).status_code,
            403,
        )
        self.assertFalse(PersonalSchemeChoice.objects.exists())

    def test_reviewed_recipient_set_and_individual_choice(self):
        """同名的个人和同名方案按主键办理，名单变化后旧批次没有任何写入。"""
        from datetime import timedelta
        from django.utils import timezone
        from apps.pm.services.operations import record_project_member
        project = self.projects[0]
        path = f"/api/hr/scheme-bindings/{project.pk}/"
        self.host.employee.full_name = self.manager.employee.full_name
        self.host.employee.save(update_fields=["full_name"])
        first = submit(self.client, self.api, self.data)["Location"]
        second = submit(self.client, self.api, self.data | {"rule": {"kind": "EQUAL", "rate": "4"}})["Location"]
        a, b = (self.client.get(url).json()["id"] for url in (first, second))
        today = timezone.localdate()
        self.room_member.valid_to = today
        self.room_member.save(update_fields=["valid_to"])
        before = self.client.get(path).json()
        self.assertEqual([p["employee_id"] for p in before["members"]], [self.manager.employee_id])
        record_project_member(project_id=project.pk, project_room_id=self.room.pk, employee_id=self.host.employee_id,
                              role_code="HOST", valid_from=today)
        record_project_member(project_id=project.pk, project_room_id=self.room.pk, employee_id=self.manager.employee_id,
                              role_code="CONTROL", valid_from=today + timedelta(days=1))
        payload = {"audience":"ALL", "scheme_id":a, "member_snapshot":before["all_members_snapshot"]}
        self.assertEqual(submit(self.client, path, payload).status_code, 409)
        self.assertFalse(ProjectSchemeOption.objects.exists())
        self.assertFalse(PersonalSchemeChoice.objects.exists())
        now = self.client.get(path)
        self.assertIn("no-store", now["Cache-Control"])
        current = now.json()
        self.assertCountEqual(current["members"], [
            {"employee_id":job.employee_id, "name":self.manager.employee.full_name, "employee_no":job.employee_no}
            for job in (self.manager, self.host)
        ])
        self.assertEqual(submit(self.client, path, payload | {"member_snapshot":current["all_members_snapshot"]}).status_code, 204)
        self.assertEqual(submit(self.client, path, {"audience":"PERSON", "scheme_id":b, "employee_id":self.host.employee_id}).status_code, 204)
        self.assertCountEqual(self.client.get(path).json()["choices"], [
            {"scheme_id":a, "employee_id":self.manager.employee_id}, {"scheme_id":b, "employee_id":self.host.employee_id},
        ])
        self.assertEqual(submit(self.client, path, payload | {"member_snapshot":None}).status_code, 400)

    def test_pm_only_menu_with_partial_team_can_choose_visible_person(self):
        """项目岗位无 HR 菜单，房间不可见时只办理名单中可见的单人。"""
        project = self.projects[0]
        dept = project.department
        scheme = self.client.get(submit(self.client, self.api, self.data)["Location"]).json()["id"]
        person = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_pm_only", password=PASSWORD,
            department=dept, department_ids=(dept.pk,), menus=("pm.project",),
            rights={"pm.project":"view", "pm.member":"view", "pm.project_room":"view", "hr.scheme_choice":"view create",
                    "hr.commission_scheme":"view"}, read_fields={"pm.project_room":("room_id",)})
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, person.username)
        endpoint = f"/api/hr/scheme-bindings/{project.pk}/"
        self.assertTrue(self.client.get(f"/api/pm/projects/{project.pk}/").json()["scheme_binding_link"])
        self.assertTrue(self.client.get("/api/pm/projects/").json()["results"][0]["scheme_binding_link"])
        preview = self.client.get(endpoint).json()
        self.assertEqual(preview["members"], [{"employee_id":self.manager.employee_id}])
        self.assertIsNone(preview["all_members_snapshot"])
        data = {"scheme_id":scheme, "audience":"PERSON", "employee_id":self.manager.employee_id}
        self.assertEqual(submit(self.client, endpoint, data).status_code, 204)
        self.assertEqual(submit(self.client, endpoint, data | {"employee_id":self.host.employee_id}).status_code, 403)
        self.assertEqual(submit(self.client, endpoint, {"scheme_id":scheme, "audience":"ALL"}).status_code, 403)
        self.assertEqual(PersonalSchemeChoice.objects.count(), 1)

    def test_scheme_creator_can_work_without_project_access(self):
        dept = self.managed_members[0].project.department
        user = create_operator(
            admin=self.admin,
            catalog=self.catalog,
            username="scheme_hr",
            password=PASSWORD,
            department=dept,
            department_ids=[dept.pk],
            rights={"hr.commission_scheme": "view create"},
            menus={"hr.commission_scheme"},
        )
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, user.username)
        self.assertFalse(self.client.get(self.api).json()["capabilities"]["can_choose_project"])
        self.assertEqual(self.client.get(self.api+"project-options/").status_code, 403)
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)
        scheme = CommissionScheme.objects.get()
        path = f"/api/hr/scheme-bindings/{self.managed_members[0].project_id}/"
        self.assertEqual(
            submit(
                self.client, path, {"scheme_id": scheme.pk, "audience": "PROJECT"}
            ).status_code,
            403,
        )
        self.assertFalse(ProjectSchemeOption.objects.exists())

    def test_position_options_scope_labels_and_disabled_history(self):
        from apps.org.models import Department

        first = self.projects[0].department
        second = Department.objects.create(code="hr-two", name="第二运营部")
        outside = Department.objects.create(code="hr-out", name="其他部门")
        positions = [Position.objects.create(department=dept, code="HOST", name="联验主播")
                     for dept in (first, second, outside)]
        Position.objects.create(department=first, code="OLD", name="历史主播", is_active=False)
        operator = create_operator(
            admin=self.admin, catalog=self.catalog, username="position_reader", password=PASSWORD,
            department=first, department_ids=(first.pk, second.pk), menus=("hr.commission_scheme",),
            rights={"hr.commission_scheme": "view create", "hr.position": "view", "hr.department": "view"},
        )
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, operator.username)
        path = self.api + "position-options/"
        first_page = self.client.get(path, {"page_size": 1}).json()
        self.assertEqual(first_page["count"], 2)
        second_page = self.client.get(path, {"page_size": 1, "page": 2}).json()
        choices = first_page["results"] + second_page["results"]
        self.assertEqual([p["department_name"] for p in choices], [first.name, second.name])
        self.assertEqual([p["id"] for p in choices], [p.pk for p in positions[:2]])
        position = positions[1]
        rule = {"kind": "POSITION", "rate": "4.5000", "position_id": position.pk}
        saved = submit(self.client, self.api, self.data | {"rule": rule})
        self.assertEqual(saved.status_code, 204)
        position.is_active = False
        position.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(path).json()["count"], 1)
        self.assertEqual(submit(self.client, self.api, self.data | {"rule": rule}).status_code, 403)
        self.assertEqual(CommissionScheme.objects.count(), 1)
        detail = self.client.get(saved["Location"]).json()
        self.assertEqual(detail["rule"], rule)
        self.assertEqual(detail["position"], choices[1] | {"is_active": False})
        self.assertEqual(self.client.get(self.api).json()["results"], [detail])

    def test_position_grant_withdrawn_after_opening_selector(self):
        from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations

        dept = self.projects[0].department
        position = Position.objects.create(department=dept, code="HOST", name="主播")
        rule = {"kind": "POSITION", "position_id": position.pk, "rate": "5"}
        saved = submit(self.client, self.api, self.data | {"rule": rule})
        operator = create_operator(admin=self.admin, catalog=self.catalog, username="scheme_operator", password=PASSWORD,
                                   department=dept, department_ids=(dept.pk,), menus=("hr.commission_scheme",),
                                   rights={"hr.commission_scheme": "view create"})
        role = create_role(actor=self.admin, catalog=self.catalog, code="job_read", name="岗位只读")
        grant = GrantRule("hr.position.action.view", "DEPT", fields=(
            FieldRule("hr.position.field.name", "PLAIN"), FieldRule("hr.position.field.is_active", "PLAIN"),
        ))
        replace_authorizations(actor=self.admin, catalog=self.catalog, role_id=role.pk, grants=(grant,))
        assignment = dict(actor=self.admin, catalog=self.catalog, role_id=role.pk, user_id=operator.pk)
        assign_role(**assignment)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, operator.username)
        path = self.api + "position-options/"
        self.assertEqual(self.client.get(path).json()["results"][0]["id"], position.pk)
        assign_role(**assignment, remove=True)
        self.assertEqual(self.client.get(path).json()["results"], [])
        self.assertNotIn("position", self.client.get(saved["Location"]).json())
        self.assertEqual(submit(self.client, self.api, self.data | {"rule": rule}).status_code, 403)
        self.assertEqual(CommissionScheme.objects.count(), 1)
        self.assertEqual(submit(self.client, self.api, self.data).status_code, 204)

    def test_position_field_permissions_apply_to_options_write_and_history(self):
        dept = self.projects[0].department
        job = Position.objects.create(department=dept, code="HOST", name="主播")
        rule = {"kind": "POSITION", "position_id": job.pk, "rate": "1"}
        saved = submit(self.client, self.api, self.data | {"rule": rule})
        for username, position_fields, scheme_fields, possible, label in (
            ("job_selected", ("name", "is_active"), ("rule",), True, {"id": job.pk, "name": job.name, "is_active": True}),
            ("job_status_hidden", ("name",), ("rule",), False, {"id": job.pk, "name": job.name}),
            ("job_name_hidden", ("is_active",), ("rule",), False, None),
            ("job_rule_hidden", ("name", "is_active"), ("plan_name",), True, None),
        ):
            with self.subTest(username=username):
                operator = create_operator(
                    admin=self.admin, catalog=self.catalog, username=username, password=PASSWORD,
                    department=dept, department_ids=(dept.pk,), menus=("hr.commission_scheme",),
                    rights={"hr.commission_scheme": "view create", "hr.position": "view"},
                    read_fields={"hr.position": position_fields, "hr.commission_scheme": scheme_fields},
                )
                self.client = Client(enforce_csrf_checks=True)
                sign_in(self.client, operator.username)
                choices = self.client.get(self.api + "position-options/").json()["results"]
                self.assertEqual(choices, [{"id": job.pk, "name": job.name, "is_active": True}] if possible else [])
                self.assertEqual(self.client.get(saved["Location"]).json().get("position"), label)
                self.assertEqual(submit(self.client, self.api, self.data | {"rule": rule}).status_code,
                                 204 if possible else 403)
        self.assertFalse(ProjectSchemeOption.objects.exists())

    def test_net_settlement_position_scheme_retries_keep_one_record(self):
        """岗位方案可在无项目时创建，重复保存使用同一请求编号。"""
        position = Position.objects.create(
            code="host", name="主播", department=self.managed_members[0].project.department
        )
        payload = self.data | {
            "basis": "NET_SETTLEMENT",
            "rule": {"kind": "POSITION", "rate": "4.5", "position_id": position.pk},
        }
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        for _ in range(2):
            self.assertEqual(submit(self.client, self.api, payload).status_code, 204)
        self.assertEqual(CommissionScheme.objects.count(), 1)
        self.assertEqual(CommissionScheme.objects.get().rule, payload["rule"])
        self.assertEqual(submit(self.client, f"/api/hr/positions/{position.pk}/delete/", {}).status_code, 400)
        self.assertTrue(Position.objects.filter(pk=position.pk).exists())
        self.assertEqual(submit(self.client, self.api, payload | {"plan_name": "另一个方案"}).status_code, 400)
        position.is_active = False
        position.save(update_fields=["is_active"])
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = str(uuid4())
        self.assertEqual(submit(self.client, self.api, payload).status_code, 403)
        self.assertFalse(ProjectSchemeOption.objects.exists())
