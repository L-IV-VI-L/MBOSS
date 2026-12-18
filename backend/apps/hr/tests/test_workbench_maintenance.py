"""正式工作台的人事资料维护、按生效日期操作和引用保护。"""
from base64 import b64encode
from datetime import timedelta

from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.models import Assignment, Employment, Position
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee, transfer_assignment
from apps.org.models import Department
from apps.rbac.models import Grant
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WorkbenchMaintenanceTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_superuser("hr-maintain", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.actor.username).status_code, 200)
        self.dept = Department.objects.create(code="TDEP", name="测试部门")
        self.pos = Position.objects.create(department=self.dept, code="TPOS", name="测试岗位")

    def test_hr_operator_can_do_hr_work_without_granting_access(self):
        """HR 经办人可维护本部门资料，角色授权与成员分配仍由平台办理。"""
        catalog = get_catalog()
        operator = User.objects.create_user("hr_operator", PASSWORD, department=self.dept, must_change_password=False)
        employee = User.objects.create_user("hr_recipient", PASSWORD, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="people_operations", name="人事经办")
        spec = catalog.resources["hr.position"]
        grants = tuple(GrantRule(f"hr.position.action.{action.key}", "DEPT", fields=tuple(
            FieldRule(f"hr.position.field.{field.key}", "PLAIN", action.allows_write and field.writable)
            for field in spec.fields if field.needs_permission)) for action in spec.actions)
        grants += (GrantRule("hr.department.action.view", "DEPT"),)
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, menus=("hr.position.menu.manage",), grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=operator.pk)
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(browser, username=operator.username).status_code, 200)
        self.assertEqual(submit(browser, "/api/hr/positions/", {
            "department_id":self.dept.pk, "code":"HR25", "name":"人事测试岗位"}).status_code, 204)
        self.assertFalse(browser.get("/api/core/auth/capabilities/").json()["platform_control"])
        menus = {menu["code"] for menu in browser.get("/api/rbac/menus/").json()["menus"]}
        self.assertIn("hr.position.menu.manage", menus)
        self.assertNotIn("rbac.role.menu.delegated", menus)
        account_roles = f"/api/rbac/accounts/{employee.pk}/roles/"
        role_update = {"role_ids":[role.pk], "expected_role_ids":[]}
        self.assertEqual(submit(browser, account_roles, role_update, method="put").status_code, 403)
        self.assertEqual(submit(browser, f"/api/rbac/roles/{role.pk}/members/{employee.pk}/", {}, method="put").status_code, 403)
        self.assertEqual(submit(browser, f"/api/rbac/roles/{role.pk}/authorizations/",
                                {"menus":[], "grants":[]}, method="put").status_code, 403)
        self.assertFalse(employee.roles.exists())
        self.assertTrue(role.grants.exists())
        self.assertEqual(submit(self.client, account_roles, role_update, method="put").status_code, 204)
        self.assertTrue(employee.roles.filter(pk=role.pk).exists())

    def test_position_grade_is_personal_from_hire_transfer_and_rehire(self):
        base = "/api/hr/positions/"
        fields = {"department_id":self.dept.pk, "code":"GRADE", "name":"可调整岗级", "default_grade_level":5}
        self.assertEqual(submit(self.client,base,dict(fields,default_grade_level=True)).status_code,400)
        self.assertEqual(submit(self.client,base,fields).status_code,204)
        position = Position.objects.get(code="GRADE")
        first = timezone.localdate()-timedelta(days=30)
        employee = {"department_id":self.dept.pk, "position_id":position.pk, "employment_type_code":"REGULAR",
                    "hired_on":first.isoformat(), "full_name":"默认岗级甲"}
        self.assertEqual(submit(self.client,"/api/hr/employees/",employee).status_code,204)
        self.assertEqual(submit(self.client,"/api/hr/employees/",dict(employee,full_name="个人零级",position_grade_level=0)).status_code,204)
        assigned = Assignment.objects.get(employment__employee__full_name="默认岗级甲")
        override = Assignment.objects.get(employment__employee__full_name="个人零级")
        self.assertEqual((assigned.position_grade_level,override.position_grade_level),(5,0))
        self.assertEqual(self.command("positions",position.pk,"edit",{"default_grade_level":7}),204)
        self.assertEqual(self.command("positions",self.pos.pk,"edit",{"default_grade_level":9}),204)
        position.refresh_from_db()
        self.assertEqual(position.name,fields["name"])
        new_job = {"department_id":self.dept.pk, "position_id":self.pos.pk, "effective_on":(first+timedelta(days=5)).isoformat()}
        self.assertEqual(self.command("employees",assigned.pk,"transfer",new_job),204)
        self.assertEqual(self.command("employees",override.pk,"transfer",dict(new_job,position_grade_level=2)),204)
        self.assertEqual(list(assigned.employment.assignments.order_by("valid_from").values_list("position_grade_level",flat=True)),[5,9])
        self.assertEqual(list(override.employment.assignments.order_by("valid_from").values_list("position_grade_level",flat=True)),[0,2])
        last = override.employment.assignments.latest("valid_from")
        self.assertEqual(self.command("employees",last.pk,"leave",{"left_on":(first+timedelta(days=10)).isoformat()}),204)
        returning = {"department_id":self.dept.pk,"position_id":position.pk,"hired_on":(first+timedelta(days=15)).isoformat(),
                     "employment_type_code":"REGULAR"}
        self.assertEqual(self.command("employees",last.pk,"rehire",returning),204)
        current = Assignment.objects.get(employment__employee=override.employment.employee, employment__episode_no=2)
        self.assertEqual(current.position_grade_level,7)
        self.assertEqual(self.command("positions",position.pk,"edit",{"default_grade_level":None}),204)
        current.refresh_from_db()
        self.assertEqual(current.position_grade_level,7)

        for row, grades in ((last, [2, 0]), (current, [7])):
            history = self.client.get(f"/api/hr/employees/{row.pk}/grade-history/")
            self.assertEqual(history.status_code, 200)
            self.assertEqual([item["position_grade_level"] for item in history.json()["results"]], grades)

    def test_grade_history_only_returns_permitted_assignment_segments(self):
        old_dept = Department.objects.create(code="OLD", name="旧部门")
        old_pos = Position.objects.create(department=old_dept, code="PAST", name="旧岗位", default_grade_level=2)
        first = timezone.localdate() - timedelta(days=4)
        job = hire_employee(full_name="跨部门岗级", hired_on=first,
                            assignment=AssignmentDetails(old_dept.pk, position_id=old_pos.pk, employment_type_code="REGULAR"))
        old = job.assignments.get()
        self.assertEqual(self.command("employees", old.pk, "transfer", {
            "effective_on": (first+timedelta(days=1)).isoformat(), "position_id": self.pos.pk,
            "department_id": self.dept.pk, "position_grade_level": 3,
        }), 204)
        current = job.assignments.latest("valid_from")
        catalog = get_catalog()
        reader = User.objects.create_user("grade_view", PASSWORD, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="grade_view", name="本部门岗级")
        visible = ["employee_id", "effective_on", "position_grade_level"]
        def allow(fields):
            grant = GrantRule("hr.employee.action.view", "CUSTOM", (self.dept.pk,),
                              tuple(FieldRule("hr.employee.field."+field,"PLAIN") for field in fields))
            replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=(grant,))
        allow(visible)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        url = f"/api/hr/employees/{current.pk}/grade-history/"
        data = self.client.get(url).json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["position_grade_level"], 3)
        self.assertNotIn("position_name", data["results"][0])
        allow(visible[:-1])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_position_grade_workbook_adopts_or_overrides_once(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from apps.hr.models import RosterImportSource
        self.command("positions",self.pos.pk,"edit",{"default_grade_level":5})
        path = "/api/hr/employees/import/"
        template = self.client.get(path+"template/")
        self.assertIn("mboss-roster-v4.xlsx",template["Content-Disposition"])
        book = load_workbook(BytesIO(template.content))
        self.assertEqual([c.value for c in book.active[1]], [
            "原人员行标识", "姓名", "部门编码", "岗位编码", "用工类型", "入职日期",
            "本人手机号", "家庭住址", "紧急联系人姓名", "紧急联系人手机号", "证件类型", "证件号码", "个人岗级"])
        choices, = book.active.data_validations.dataValidation
        self.assertEqual((str(choices.sqref), choices.formula1), ("E2:E201", '"正式员工,试用期,实习生,兼职"'))
        for key, grade in (("01", None),("02", 0)):
            book.active.append([key,"岗级导入"+key,self.dept.code,self.pos.code,"REGULAR","2026-10-01", *([None]*6),grade])
        out = BytesIO()
        book.save(out)
        book.close()
        params = {"source_record_key":"grade-book","workbook_data":b64encode(out.getvalue()).decode()}
        preview = submit(self.client,path+"preflight/",params).json()
        self.assertTrue(preview["ok"], preview)
        params["preview_token"] = preview["preview_token"]
        self.assertTrue(submit(self.client,path+"commit/",params).json()["committed"])
        self.command("positions",self.pos.pk,"edit",{"default_grade_level":8})
        replay = submit(self.client,path+"commit/",params).json()
        self.assertEqual([row["status"] for row in replay["rows"]],["REUSE","REUSE"])
        self.assertEqual([source.employment.assignments.get().position_grade_level for source in
                          RosterImportSource.objects.order_by("source_line_key")],[5,0])

    def command(self, resource, pk, action, data=None):
        return submit(self.client, f"/api/hr/{resource}/{pk}/{action}/", data or {}).status_code

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()},
                       MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
    def test_roster_profile_create_read_patch_and_rollback(self):
        """验证正式接口、各表字段、缺省保留以及敏感信息的读取边界。"""
        from apps.hr.models import EmployeePrivate

        day = timezone.localdate()
        base = {"full_name":"花名册联验", "department_id":self.dept.pk, "position_id":self.pos.pk,
                "hired_on":day.isoformat(), "employment_type_code":"PROBATION"}
        extras = {"job_title":"执行负责人", "grade_code":"P3", "position_grade_level":3, "probation_months":2,
                  "probation_ends_on":(day+timedelta(days=58)).isoformat(), "mobile":"13900000001",
                  "emergency_contact_name":"样例联系人", "emergency_contact_phone":"13900000002", "home_address":"样例住址",
                  "identity_type_code":"OTHER", "identity_number":"SAMPLE-1001"}
        url = "/api/hr/employees/"
        for field in ("mobile", "emergency_contact_phone"):
            self.assertEqual(submit(self.client, url, {**base, **extras, field:"1234567"}).status_code, 400)
            self.assertFalse(Employment.objects.exists())
        self.assertEqual(submit(self.client, url, {**base, **extras}).status_code, 204)
        row = Assignment.objects.get()
        path = f"{url}{row.pk}/"
        self.assertEqual(row.position_grade_level, 3)
        self.assertEqual(row.employment.probation_months, 2)
        private = EmployeePrivate.objects.get()
        self.assertNotIn(b"13900000001", bytes(private.contact_ciphertext))
        self.assertNotIn(b"SAMPLE-1001", bytes(private.identity_ciphertext))
        summary = self.client.get(url).json()["results"][0]
        self.assertNotIn("mobile", summary)
        detail = self.client.get(path).json()
        for field in extras.keys() - {"identity_number"}:
            self.assertEqual(detail[field], extras[field])
        self.assertNotIn("identity_number", detail)
        self.assertEqual(self.command("employees", row.pk, "edit", {"home_address":None,"job_title":"新职务"}), 204)
        self.assertEqual(self.command("employees", row.pk, "edit", {"mobile":"bad","job_title":"应回滚"}), 400)
        self.assertEqual(self.command("employees", row.pk, "edit", {"manager_employee_id":row.employment.employee_id}), 400)
        detail = self.client.get(path).json()
        self.assertEqual((detail["home_address"],detail["mobile"],detail["job_title"]), (None,"13900000001","新职务"))
        self.assertEqual(submit(self.client, url, {**base, **extras}).status_code, 400)
        self.assertEqual(Employment.objects.count(), 1)
        self.assertEqual(submit(self.client, url, {**base, "manager_employee_id":row.employment.employee_id}).status_code, 204)
        self.assertEqual(Assignment.objects.exclude(pk=row.pk).get().manager_employee_id, row.employment.employee_id)

        reader = User.objects.create_user("roster_fields_reader", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor, catalog=catalog, code="roster_fields", name="任职信息阅读")
        grants = (GrantRule("hr.employee.action.view","ALL", fields=(FieldRule("hr.employee.field.job_title","PLAIN"),)),)
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        limited = self.client.get(path).json()
        self.assertEqual(limited["job_title"],"新职务")
        self.assertNotIn("mobile", limited)
        self.assertNotIn("identity_type_code", limited)
        self.assertEqual(self.command("employees", row.pk, "edit", {"mobile":"13900000003"}), 403)

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()},
                       MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
    def test_verified_roster_source_corrections_history_and_resident_precedence(self):
        """无证件补录可组合筛选；更正只影响所选字段，按证件替代后旧依据不得重新生效。"""
        from apps.hr.models import EmployeeDemographicRevision
        today = timezone.localdate()
        url = "/api/hr/employees/"
        base = {"full_name":"核验资料样例","department_id":self.dept.pk,"position_id":self.pos.pk,
                "hired_on":today.isoformat(),"employment_type_code":"REGULAR"}
        self.assertEqual(submit(self.client,url,{**base,"verified_sex":"F"}).status_code,400)
        self.assertFalse(Employment.objects.exists())
        self.assertEqual(submit(self.client,url,{**base,"verified_sex":"F","demographic_source_ref":"QA档案-01"}).status_code,204)
        row = Assignment.objects.get()
        path = f"{url}{row.pk}/"
        self.assertEqual(self.client.get(url,{"sex":"F"}).json()["count"],1)
        self.assertEqual(self.client.get(url,{"age_min":"0"}).json()["count"],0)
        self.assertEqual(self.command("employees",row.pk,"edit",{"verified_birth_on":"1999-01-01","demographic_source_ref":"QA档案-02"}),204)
        age = today.year-1999
        query = {"search":"核验资料","age_min":age,"age_max":age,"sex":"F"}
        self.assertEqual(self.client.get(url,query).json()["count"],1)
        self.assertEqual(self.command("employees",row.pk,"edit",{"verified_sex":"M","demographic_source_ref":"QA档案-03"}),204)
        self.assertEqual(self.client.get(url,query).json()["count"],0)
        self.assertEqual(self.client.get(url,{**query,"sex":"M"}).json()["count"],1)
        detail = self.client.get(path).json()
        self.assertEqual((detail["verified_birth_on"],detail["verified_sex"],detail["age"]),("1999-01-01","M",age))
        history = self.client.get(path+"verification-history/",{"page_size":1,"page":2}).json()
        self.assertEqual(history["count"],3)
        self.assertEqual(history["results"][0]["values"],{"verified_birth_on":"1999-01-01"})
        self.assertEqual(history["results"][0]["actor_id"],self.actor.pk)
        for revision in EmployeeDemographicRevision.objects.all():
            self.assertNotIn(b"1999-01-01", bytes(revision.ciphertext))
            self.assertNotIn("档案".encode(), bytes(revision.ciphertext))
        reader = User.objects.create_user("verify_age_only",PASSWORD,must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor,catalog=catalog,code="verified_age",name="核验年龄查询")
        grants = (GrantRule("hr.employee.action.view","CUSTOM",(self.dept.pk,),
                            (FieldRule("hr.employee.field.age","PLAIN"),)),)
        replace_authorizations(actor=self.actor,catalog=catalog,role_id=role.pk,grants=grants,menus=("hr.employee.menu.manage",))
        assign_role(actor=self.actor,catalog=catalog,role_id=role.pk,user_id=reader.pk)
        limited = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(limited,username=reader.username).status_code,200)
        self.assertEqual(limited.get(url,{"age_min":age}).json()["count"],1)
        self.assertEqual(limited.get(url,{"sex":"M"}).status_code,403)
        self.assertNotIn("verified_birth_on",limited.get(path).json())
        self.assertNotIn("verification_history_for_assignment",limited.get(path).json())
        self.assertEqual(limited.get(path+"verification-history/").status_code,403)
        self.assertEqual(self.command("employees",row.pk,"edit",{"identity_type_code":"CN_ID","identity_number":"990000200003010024"}),204)
        self.assertEqual(self.client.get(path).json()["sex"],"F")
        self.assertIsNone(self.client.get(path).json()["verified_birth_on"])
        self.assertEqual(self.command("employees",row.pk,"edit",{"verified_sex":"M","demographic_source_ref":"test"}),400)
        self.assertEqual(self.command("employees",row.pk,"edit",{"identity_type_code":"PASSPORT","identity_number":"QA-123"}),204)
        self.assertIsNone(self.client.get(path).json()["sex"])
        self.assertEqual(self.client.get(path+"verification-history/").json()["count"],4)

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()},
                       MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
    def test_resident_id_derivations_queries_and_private_fields(self):
        """只用合成身份证验证入库校验、按周岁与性别取交集，以及旧数据空值。"""
        from unittest.mock import patch
        from apps.hr.services.identity_demographics import parse_resident_id
        from apps.infra.models import AuditLog
        from datetime import date
        number = "990000200003010024"
        self.assertEqual(parse_resident_id(number,date(2026,2,28)), {"age":25,"sex":"F"})
        self.assertEqual(parse_resident_id(number,date(2026,3,1)), {"age":26,"sex":"F"})
        url = "/api/hr/employees/"
        today = timezone.localdate()
        data = {"full_name":"身份证筛选样例","department_id":self.dept.pk,"position_id":self.pos.pk,
                "hired_on":today.isoformat(),"employment_type_code":"REGULAR","identity_type_code":"CN_ID"}
        self.assertEqual(submit(self.client, url, {**data,"identity_number":number[:-1]+"0"}).status_code,400)
        self.assertFalse(Employment.objects.exists())
        self.assertEqual(submit(self.client, url, {**data,"identity_number":number}).status_code,204)
        known = Assignment.objects.get()
        self.assertEqual(submit(self.client, url, {k:v for k,v in data.items() if k!="identity_type_code"}).status_code,204)
        unknown = Assignment.objects.exclude(pk=known.pk).get()
        age = parse_resident_id(number,today)["age"]
        q = {"age_min":str(age),"age_max":str(age),"sex":"F","page_size":"1"}
        result = self.client.get(url,q)
        self.assertEqual(result.status_code,200,result.content)
        self.assertEqual(result.json()["count"],1)
        self.assertEqual(result.json()["results"][0]["id"],known.pk)
        for query in ({"sex":"M"},{"age_max":str(age-1)},{"age_min":str(age+1)}):
            self.assertEqual(self.client.get(url,query).json()["count"],0)
        for query in ({"sex":"?"},{"age_min":"-1"},{"age_min":30,"age_max":20}):
            self.assertEqual(self.client.get(url,query).status_code,400)
        detail = self.client.get(f"{url}{known.pk}/").json()
        self.assertEqual((detail["age"],detail["sex"]), (age,"F"))
        self.assertNotIn(number,str(detail))
        self.assertNotIn("age",result.json()["results"][0])
        self.assertIsNone(self.client.get(f"{url}{unknown.pk}/").json().get("age"))
        self.assertTrue(AuditLog.objects.filter(resource_code="hr.employee",detail__operation="roster.demographics.filter").exists())
        # 查询年龄不会解密不符合前置查询条件的员工证件。
        with patch("apps.hr.roster_filters.read_demographics", side_effect=AssertionError):
            self.assertEqual(self.client.get(url,{"age_min":0,"search":"无此员工"}).json()["count"],0)

    @override_settings(MBOSS_PAYROLL_ACTIVE_KEY="test", MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()},
                       MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
    def test_age_only_reader_loses_access_after_rehire_into_another_department(self):
        """原部门拥有年龄明文权，返聘后仍不能从历史记录反推新部门维护的证件。"""
        from apps.hr.services.employee_profiles import update_employee_profile
        today = timezone.localdate()
        job = hire_employee(full_name="跨部门身份证样例", hired_on=today-timedelta(days=10),
                            assignment=AssignmentDetails(self.dept.pk,position_id=self.pos.pk,employment_type_code="REGULAR"))
        old = job.assignments.get()
        update_employee_profile(employee_id=job.employee_id, identity_type_code="CN_ID",identity_number="990000200003010024")
        reader = User.objects.create_user("roster_age_reader",PASSWORD,must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor,catalog=catalog,code="roster_age",name="单部门年龄读取")
        grants = (GrantRule("hr.employee.action.view","CUSTOM",(self.dept.pk,),tuple(
            FieldRule(f"hr.employee.field.{key}","PLAIN") for key in ("left_on","age")
        )),)
        replace_authorizations(actor=self.actor,catalog=catalog,role_id=role.pk,grants=grants)
        assign_role(actor=self.actor,catalog=catalog,role_id=role.pk,user_id=reader.pk)
        limited = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(limited,username=reader.username).status_code,200)
        url = "/api/hr/employees/"
        self.assertEqual(limited.get(url,{"age_min":0}).json()["count"],1)
        self.assertEqual(limited.get(url,{"sex":"F"}).status_code,403)
        attrs = limited.get(f"{url}{old.pk}/").json()
        self.assertIsInstance(attrs["age"],int)
        self.assertNotIn("sex",attrs)
        other = Department.objects.create(code="NEWDEPT",name="返聘部门")
        position = Position.objects.create(department=other,code="REHIREPOS",name="返聘岗")
        self.assertEqual(self.command("employees",old.pk,"leave",{"left_on":(today-timedelta(days=2)).isoformat()}),204)
        self.assertEqual(self.command("employees",old.pk,"rehire",{"hired_on":today.isoformat(),"department_id":other.pk,
            "position_id":position.pk,"employment_type_code":"REGULAR"}),204)
        self.assertEqual(limited.get(url,{"employment_state":"left"}).json()["count"],1)
        self.assertEqual(limited.get(url,{"employment_state":"left","age_min":0}).json()["count"],0)
        self.assertNotIn("age",limited.get(f"{url}{old.pk}/").json())

    def test_roster_filters_use_the_selected_employment_and_reject_invalid_ranges(self):
        """同一员工再入职后，旧工号和旧岗级只命中离职任用。"""
        today = timezone.localdate()
        hired = today - timedelta(days=40)
        job = hire_employee(full_name="组合查询样例", hired_on=hired,
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk,
                                                         position_grade_level=3, employment_type_code="REGULAR"))
        row = job.assignments.get()
        left = today - timedelta(days=5)
        self.assertEqual(self.command("employees", row.pk, "leave", {"left_on":left.isoformat()}), 204)
        self.assertEqual(self.command("employees", row.pk, "rehire", {"hired_on":today.isoformat(),
            "department_id":self.dept.pk, "position_id":self.pos.pk, "employment_type_code":"REGULAR"}), 204)
        path = "/api/hr/employees/"
        params = {"employment_state":"left", "search":job.employee_no, "department_id":self.dept.pk,
                  "position_id":self.pos.pk, "grade_min":3, "grade_max":3,
                  "hired_from":hired.isoformat(), "hired_to":hired.isoformat()}
        options = self.client.get(path+"filter-options/").json()
        for key in ("department_id", "position_id", "project_id"):
            self.assertTrue(options.get(key), (key, options))
        self.assertIn(self.dept.pk, [r["id"] for r in self.client.get(path+"filter-options/department_id/").json()["results"]])
        old = self.client.get(path, params)
        self.assertEqual(old.status_code, 200, old.content)
        self.assertEqual([item["id"] for item in old.json()["results"]], [row.pk])
        self.assertEqual(self.client.get(path, {**params, "employment_state":"current"}).json()["count"], 0)
        self.assertEqual(self.client.get(path, {"search":"组合查询"}).json()["count"], 1)
        for query in ({"grade_min":4,"grade_max":3}, {"hired_from":"2026-02-30"}, {"department_id":"0"}, {"sort_by":"name"}):
            self.assertEqual(self.client.get(path, query).status_code, 400, query)
        self.assertEqual(self.client.get(path + "?grade_min=1&grade_min=2").status_code, 400)

    def test_roster_departments_follow_each_assignment_and_directory_permissions(self):
        """换部门、离职再入职、改名和旧任职缺快照，均按各行的部门及目录读权核对。"""
        today = timezone.localdate()
        other = Department.objects.create(code="PASTORG", name="原直播部")
        old = hire_employee(full_name="部门核对员工", employee_no="ORG-PAST", hired_on=today-timedelta(days=50),
                            assignment=AssignmentDetails(self.dept.pk, "运营", "REGULAR"))
        last = transfer_assignment(employment_id=old.pk, effective_on=today-timedelta(days=20),
                                   assignment=AssignmentDetails(other.pk, "运营", "REGULAR"))
        leave_employment(employment_id=old.pk, left_on=today-timedelta(days=8))
        current = rehire_employee(employee_id=old.employee_id, employee_no="ORG-NEW", hired_on=today,
                                  assignment=AssignmentDetails(self.dept.pk, "运营", "REGULAR")).assignments.get()
        pending = hire_employee(full_name="部门核对新人", employee_no="ORG-FUTURE", hired_on=today+timedelta(days=2),
                                assignment=AssignmentDetails(other.pk, "运营", "REGULAR")).assignments.get()
        Department.objects.filter(pk=other.pk).update(name="直播事业部", is_active=False)
        Assignment.objects.filter(pk=pending.pk).update(department_name_snapshot=None)
        path = "/api/hr/employees/"

        def check(state, row, expected):
            listing = self.client.get(path, {"employment_state":state})
            detail = self.client.get(f"{path}{row.pk}/")
            self.assertEqual((listing.status_code, detail.status_code), (200, 200))
            listed = next(item for item in listing.json()["results"] if item["id"] == row.pk)
            for result in (listed, detail.json()):
                self.assertEqual({k:v for k,v in result.items() if k.startswith("department_")}, expected)

        current_values = {"department_id":self.dept.pk, "department_name":self.dept.name, "department_name_snapshot":self.dept.name}
        check("current", current, current_values)
        check("left", last, {"department_id":other.pk, "department_name":"直播事业部", "department_name_snapshot":"原直播部"})
        check("pending", pending, {"department_id":other.pk, "department_name":"直播事业部"})

        catalog = get_catalog()
        reader = User.objects.create_user("roster_org_reader", PASSWORD, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="roster_org_view", name="花名册部门读取")
        def grants(employee_fields, directory_name):
            rules = [GrantRule("hr.employee.action.view", "ALL", fields=tuple(
                FieldRule("hr.employee.field."+field, "PLAIN") for field in employee_fields))]
            if directory_name is not None:
                fields = (FieldRule("hr.department.field.name", "PLAIN"),) if directory_name else ()
                rules.append(GrantRule("hr.department.action.view", "CUSTOM", (self.dept.pk,), fields))
            replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=tuple(rules))
        grants(("department_id", "left_on"), True)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        check("current", current, current_values)
        check("left", last, {"department_id":other.pk})
        grants(("department_id",), False)
        check("current", current, {"department_id":self.dept.pk})
        grants(("department_id",), None)
        check("current", current, {"department_id":self.dept.pk})
        grants(("left_on",), True)
        check("current", current, {})

    def test_roster_position_names_follow_the_selected_assignment_and_permissions(self):
        """按任职时的名称匹配，旧任用与新部门的其他员工不能串入。"""
        day = timezone.localdate()
        other = Department.objects.create(code="OTHERJOB", name="其他岗位部门")
        def details(department, name):
            return AssignmentDetails(department.pk, name, "REGULAR")

        job = hire_employee(full_name="岗位查询甲", employee_no="ROSTER-A1", hired_on=day-timedelta(days=60), assignment=details(self.dept, "最初岗位"))
        transfer_assignment(employment_id=job.pk, effective_on=day-timedelta(days=20), assignment=details(self.dept, "离职时岗位"))
        leave_employment(employment_id=job.pk, left_on=day-timedelta(days=5))
        new = rehire_employee(employee_id=job.employee_id, employee_no="ROSTER-A2", hired_on=day, assignment=details(self.dept, "当前岗位"))
        hire_employee(full_name="岗位查询乙", employee_no="ROSTER-B", hired_on=day, assignment=details(self.dept, "当前岗位"))
        hire_employee(full_name="其他部门样例", employee_no="ROSTER-C", hired_on=day, assignment=details(other, "部门外岗位"))
        hire_employee(full_name="未来入职样例", employee_no="ROSTER-D", hired_on=day+timedelta(days=4), assignment=details(self.dept, "入职时岗位"))
        path = "/api/hr/employees/"
        choices = path+"filter-options/position-names/"
        def names(**params):
            response = self.client.get(choices, params)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()["results"]

        self.assertTrue(self.client.get(path+"filter-options/").json()["position_name"])
        self.assertEqual(set(names()), {"当前岗位", "部门外岗位"})
        self.assertEqual(names(department_id=self.dept.pk), ["当前岗位"])
        self.assertEqual(names(employment_state="left"), ["离职时岗位"])
        self.assertEqual(names(employment_state="pending"), ["入职时岗位"])
        page = self.client.get(choices, {"page_size":1}).json()
        self.assertEqual(page["count"], 2)
        self.assertNotEqual(page["results"], names(page=2, page_size=1))
        for state, name, number in (("current", "当前岗位", new.employee_no), ("left", "离职时岗位", job.employee_no)):
            found = self.client.get(path, {"employment_state":state, "position_name":name,
                                         "search":"岗位查询甲", "department_id":self.dept.pk}).json()
            self.assertEqual([row["employee_no"] for row in found["results"]], [number])
        self.assertEqual(self.client.get(path, {"position_name":"最初岗位"}).json()["count"], 0)
        for params in ({"position_name":"当前岗位", "position_id":self.pos.pk}, {"position_name":" "}, {"position_name":"岗"*65}):
            self.assertEqual(self.client.get(path, params).status_code, 400)
        self.assertEqual(self.client.get(choices, {"employment_state":"removed"}).status_code, 400)
        self.assertEqual(self.client.get(choices+"?department_id=1&department_id=2").status_code, 400)

        reader = User.objects.create_user("roster_names_reader", PASSWORD, department=self.dept, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor, catalog=catalog, code="roster_names_view", name="本部门任职名称")
        rule = GrantRule("hr.employee.action.view", "DEPT", fields=(FieldRule("hr.employee.field.position_name", "PLAIN"),))
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=(rule,))
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        self.assertEqual(names(), ["当前岗位"])
        self.assertEqual(self.client.get(path, {"position_name":"部门外岗位"}).json()["count"], 0)
        self.assertEqual(self.client.get(path, {"position_name":"当前岗位"}).json()["count"], 2)
        for params in ({"employment_state":"pending"}, {"employment_state":"left"}, {"department_id":other.pk}):
            self.assertEqual(self.client.get(choices, params).status_code, 403)
        self.assertEqual(self.client.get(path+"filter-options/position_id/").status_code, 403)

    def test_roster_retains_assignment_name_when_the_catalog_is_renamed(self):
        """同一编号更名后，按岗位名称能分开两批任职，按编号仍能查到两批。"""
        path = "/api/hr/employees/"
        details = AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR")
        old_name = self.pos.name
        first = hire_employee(full_name="更名前入职", hired_on=timezone.localdate(), assignment=details)
        new_name = "新编导岗"
        self.assertEqual(self.command("positions", self.pos.pk, "edit", {"name":new_name}), 204)
        second = hire_employee(full_name="更名后入职", hired_on=timezone.localdate(), assignment=details)
        names = self.client.get(path+"filter-options/position-names/").json()["results"]
        self.assertEqual(set(names), {old_name, new_name})
        for name, job in ((old_name, first), (new_name, second)):
            rows = self.client.get(path, {"position_name":name}).json()["results"]
            self.assertEqual([row["employee_no"] for row in rows], [job.employee_no])
        self.assertEqual(self.client.get(path, {"position_id":self.pos.pk}).json()["count"], 2)

    def test_project_history_and_filter_respect_rehire_and_membership_end_dates(self):
        """项目筛选按最后在职日，详情按任用与项目的交集；另一段任用不串入。"""
        from apps.pm.models import Client as BrandClient, Project, ProjectMember
        today = timezone.localdate()
        first = today - timedelta(days=20)
        left = today - timedelta(days=5)
        job = hire_employee(full_name="两次任用项目样例", hired_on=first,
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR"))
        old = job.assignments.get()
        self.assertEqual(self.command("employees", old.pk, "leave", {"left_on":left.isoformat()}), 204)
        self.assertEqual(self.command("employees", old.pk, "rehire", {"hired_on":today.isoformat(),
            "department_id":self.dept.pk, "position_id":self.pos.pk, "employment_type_code":"REGULAR"}), 204)
        new = Assignment.objects.exclude(employment=job).get()
        client = BrandClient.objects.create(name="项目查询客户", client_code="C2026010001", code_month=first.replace(day=1),
                                             sequence_no=1, create_request_key="roster-client", create_request_fingerprint="a"*64)
        def project(number, start, end=None):
            row = Project.objects.create(project_code=f"P202601{number:04}", code_month=first.replace(day=1), sequence_no=number,
                client=client, department=self.dept, name=f"品牌{number}", starts_on=start,
                create_request_key=f"roster-project-{number}", create_request_fingerprint="a"*64)
            ProjectMember.objects.create(project=row, employee_id=job.employee_id, role_code="MANAGER",
                role_name_snapshot="部门经理", valid_from=start, valid_to=end,
                status_code="CONFIRMED", confirmed_at=timezone.now())
            return row
        project_a = project(1, first-timedelta(days=1), left+timedelta(days=1))
        project_b = project(2, today)
        url = "/api/hr/employees/"
        params = {"employment_state":"left", "project_id":project_a.pk}
        self.assertEqual([r["id"] for r in self.client.get(url, params).json()["results"]], [old.pk])
        self.assertEqual(self.client.get(url, {"project_id":project_a.pk}).json()["count"], 0)
        self.assertEqual(self.client.get(url, {**params,"project_id":project_b.pk}).json()["count"], 0)
        old_items = self.client.get(f"{url}{old.pk}/projects/").json()["results"]
        self.assertEqual([(r["project_id"],r["starts_on"],r["ends_on"]) for r in old_items],
                         [(project_a.pk,first.isoformat(),left.isoformat())])
        self.assertEqual([r["project_id"] for r in self.client.get(f"{url}{new.pk}/projects/").json()["results"]], [project_b.pk])

    def test_roster_filter_permissions_protect_options_counts_and_project_history(self):
        """仅获姓名读取权时可查姓名，不能借岗级或项目选项反推数据。"""
        job = hire_employee(full_name="查询权限样例", hired_on=timezone.localdate(),
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR"))
        reader = User.objects.create_user("roster_filter_reader", PASSWORD, must_change_password=False)
        catalog = get_catalog()
        role = create_role(actor=self.actor, catalog=catalog, code="roster_filter_read", name="姓名查询")
        grants = (GrantRule("hr.employee.action.view", "ALL", fields=(FieldRule("hr.employee.field.full_name", "PLAIN"),)),)
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        path = "/api/hr/employees/"
        options = self.client.get(path+"filter-options/").json()
        self.assertTrue(options["search"])
        self.assertFalse(options["grade"])
        self.assertFalse(options["age"])
        self.assertFalse(options["sex"])
        self.assertFalse(options["position_name"])
        self.assertEqual(self.client.get(path+"filter-options/position-names/").status_code, 403)
        self.assertEqual(self.client.get(path, {"position_name":self.pos.name}).status_code, 403)
        self.assertEqual(self.client.get(path, {"age_min":18}).status_code,403)
        self.assertEqual(self.client.get(path, {"sex":"F"}).status_code,403)
        self.assertNotIn("project_id", options)
        self.assertEqual(self.client.get(path+"filter-options/project_id/").status_code, 403)
        self.assertEqual(self.client.get(path, {"search":job.employee_no}).json()["count"], 0)
        for query in ({"grade_min":"0"}, {"department_id":self.dept.pk}, {"project_id":1}):
            self.assertEqual(self.client.get(path, query).status_code, 403)
        detail = path + str(job.assignments.get().pk) + "/"
        restricted = self.client.get(detail).json()
        self.assertNotIn("age", restricted)
        self.assertNotIn("sex", restricted)
        self.assertNotIn("projects_for_assignment", restricted)
        self.assertEqual(self.client.get(detail+"projects/").status_code, 403)

    def test_catalog_mutations_keep_used_records_and_reject_cycles(self):
        self.assertEqual(self.command("departments", self.dept.pk, "edit", {"name":"修改部门"}), 204)
        self.assertEqual(self.command("departments", self.dept.pk, "delete"), 400)
        self.assertEqual(self.command("departments", self.dept.pk, "reparent", {"parent_id":self.dept.pk}), 400)
        self.assertEqual(self.command("positions", self.pos.pk, "edit", {"name":"修改岗位"}), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "disable"), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "enable"), 204)
        self.assertEqual(self.command("positions", self.pos.pk, "delete"), 204)
        self.assertEqual(self.command("departments", self.dept.pk, "delete"), 204)

    def test_both_department_forms_share_sequence_and_positions_use_their_department(self):
        path = "/api/hr/departments/"
        root = submit(self.client, "/api/org/departments/", {"name": "一级"}).json()
        self.assertEqual(root["code"], "D0001")
        self.assertEqual(submit(self.client, path, {"name": "二级", "parent_id": root["id"]}).status_code, 204)
        middle = Department.objects.get(name="二级")
        self.assertEqual((middle.code, middle.parent_id), ("D0002", root["id"]))
        self.assertEqual(submit(self.client, path, {"name": "三级", "parent_id": middle.pk}).status_code, 204)
        leaf = Department.objects.get(name="三级")
        self.assertEqual(leaf.code, "D0003")
        self.assertEqual(self.command("departments", leaf.pk, "delete"), 204)
        self.assertEqual(submit(self.client, path, {"name": "新顶级"}).status_code, 204)
        self.assertEqual(Department.objects.get(name="新顶级").code, "D0004")
        self.assertEqual(self.command("departments", middle.pk, "reparent", {}), 204)
        self.assertEqual(self.command("departments", middle.pk, "edit", {"name": "运营"}), 204)
        middle.refresh_from_db()
        self.assertEqual((middle.code, middle.parent_id), ("D0002", None))
        Position.objects.create(department=middle, name="已停用", code="P0001", is_active=False)
        for dept_id, expected in ((middle.pk, "P0002"), (root["id"], "P0001")):
            response = submit(self.client, "/api/hr/positions/", {"department_id": dept_id, "name": "场控"})
            self.assertEqual(response.status_code, 204)
            self.assertEqual(Position.objects.get(department_id=dept_id, name="场控").code, expected)
        position = Position.objects.get(department=middle, name="场控")
        self.assertEqual(self.command("positions", position.pk, "delete"), 204)
        self.assertEqual(submit(self.client, "/api/hr/positions/", {
            "department_id": middle.pk, "name": "主播", "default_grade_level": 5,
        }).status_code, 204)
        self.assertEqual(Position.objects.get(department=middle, name="主播").code, "P0003")

    def test_department_levels_follow_parent_changes_across_pages(self):
        path = "/api/hr/departments/"
        middle = Department.objects.create(code="D-MIDDLE", name="二级", parent=self.dept)
        leaf = Department.objects.create(code="D-LEAF", name="三级", parent=middle)
        query = {"hierarchy": 1, "page_size": 1, "page": 3}
        row = self.client.get(path, query).json()["results"][0]
        self.assertEqual((row["id"], row["hierarchy_level"], row["parent_name"]), (leaf.pk, 3, "二级"))
        root = self.client.get(path, {**query, "page": 1}).json()["results"][0]
        self.assertEqual((root["id"], root["parent_id"], root["hierarchy_level"]), (self.dept.pk, None, 1))
        self.assertNotIn("parent_name", root)
        self.assertNotIn("hierarchy_level", self.client.get(path).json()["results"][0])
        self.assertEqual(self.client.get(path, {"hierarchy": 0}).status_code, 400)
        self.assertEqual(self.client.get(path + "?hierarchy=1&hierarchy=1").status_code, 400)
        self.assertEqual(self.command("departments", middle.pk, "reparent", {"parent_id": leaf.pk}), 400)
        self.assertEqual(self.command("departments", middle.pk, "reparent", {}), 204)
        self.assertEqual(self.command("departments", middle.pk, "edit", {"name": "新名称"}), 204)
        changed = self.client.get(path, query)
        self.assertIn("no-store", changed["Cache-Control"])
        updated = changed.json()["results"][0]
        self.assertEqual((updated["hierarchy_level"], updated["parent_name"]), (2, "新名称"))

    def test_hierarchy_does_not_disclose_unreadable_parent_or_invent_a_root(self):
        path = "/api/hr/departments/"
        middle = Department.objects.create(code="D-SCOPED", name="范围根", parent=self.dept)
        leaf = Department.objects.create(code="D-CHILD", name="子部门", parent=middle)
        catalog = get_catalog()
        user = User.objects.create_user("hierarchy_reader", PASSWORD, department=middle, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="hierarchy_read", name="层级查阅")
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=user.pk)
        self.assertEqual(sign_in(self.client, username=user.username).status_code, 200)

        def read(fields):
            grant = GrantRule("hr.department.action.view", "DEPT_AND_CHILD", fields=tuple(
                FieldRule("hr.department.field." + key, "PLAIN") for key in fields))
            replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk,
                                   menus=("hr.department.menu.manage",), grants=(grant,))
            page = self.client.get(path, {"hierarchy": 1}).json()
            self.assertEqual(page["count"], 2)
            return {row["id"]: row for row in page["results"]}

        rows = read(("name", "parent_id"))
        self.assertNotIn("parent_name", rows[middle.pk])
        self.assertEqual(rows[leaf.pk]["parent_name"], "范围根")
        self.assertTrue(all("hierarchy_level" not in item for item in rows.values()))
        for fields in (("name",), ("parent_id",)):
            rows = read(fields)
            self.assertTrue(all("parent_name" not in item and "hierarchy_level" not in item for item in rows.values()))

    def test_roster_and_catalog_queries_scale_by_page(self):
        """增加同范围行数不应重复加载每个权限，选项仍保留完整的可见字段和层级。"""
        for number in range(5):
            hire_employee(full_name="检索样本" + "甲乙丙丁戊"[number], hired_on=timezone.localdate(),
                          assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk,
                                                       employment_type_code="REGULAR"))
            Department.objects.create(code=f"SRCH{number}", name=f"部门{number}", parent=self.dept)
            Position.objects.create(department=self.dept, code=f"POS{number}", name=f"岗位{number}")

        def page(path, size, **params):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(f"/api/hr/{path}/", {"page_size": size, **params})
            self.assertEqual(response.status_code, 200)
            # 只计权限来源，敏感字段读取的审计仍要逐条保留。
            grant_table = connection.ops.quote_name(Grant._meta.db_table)
            grants = sum(f"FROM {grant_table}" in q["sql"] for q in queries)
            return response.json(), grants

        for name, filters in (("employees", {"search": "检索样本"}),
                              ("departments", {"hierarchy": "create"}), ("positions", {})):
            with self.subTest(resource=name):
                single, single_queries = page(name, 1, **filters)
                full, full_queries = page(name, 20, **filters)
                self.assertGreater(single_queries, 0)
                self.assertGreaterEqual(len(full["results"]), 5)
                self.assertEqual(single["results"], full["results"][:1])
                self.assertEqual(single_queries, full_queries)
                if name != "employees":
                    choices, choice_queries = page(name, 20, choices=1, **filters)
                    self.assertLess(choice_queries, full_queries)
                    self.assertEqual(choices["capabilities"], full["capabilities"])
                    self.assertEqual(choices["results"], [
                        {k: v for k, v in row.items() if k not in {"actions", "action_fields"}}
                        for row in full["results"]
                    ])
        for params in ("choices=0", "choices=1&choices=1", "hierarchy=unknown&choices=1"):
            self.assertEqual(self.client.get("/api/hr/departments/?" + params).status_code, 400)

    def test_department_parent_choices_check_creation_at_each_target(self):
        path = "/api/hr/departments/"
        other = Department.objects.create(code="D-OTHER", name="其他部门")
        catalog = get_catalog()
        user = User.objects.create_user("dept_creator", PASSWORD, department=self.dept, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="dept_creator", name="部门建档")
        view = GrantRule("hr.department.action.view", "ALL", fields=(FieldRule("hr.department.field.name", "PLAIN"),))
        create = GrantRule("hr.department.action.create", "DEPT", fields=tuple(
            FieldRule("hr.department.field." + key, can_write=True) for key in ("name", "code", "parent_id")))
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, menus=("hr.department.menu.manage",),
                               grants=(view, create))
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=user.pk)
        self.assertEqual(sign_in(self.client, username=user.username).status_code, 200)
        options = self.client.get(path, {"hierarchy": "create"}).json()
        # 轻量选择器沿用本人的创建目标授权，不能因为省略行命令而扩大可选范围。
        compact = self.client.get(path, {"hierarchy": "create", "choices": 1}).json()
        self.assertEqual(compact["capabilities"], options["capabilities"])
        self.assertEqual(compact["results"], [
            {k: v for k, v in row.items() if k not in {"actions", "action_fields"}}
            for row in options["results"]
        ])
        self.assertFalse(options["capabilities"]["can_create_root"])
        self.assertEqual({row["id"]: row["can_create_child"] for row in options["results"]},
                         {self.dept.pk: True, other.pk: False})
        body = {"name": "组"}
        self.assertEqual(submit(self.client, path, body).status_code, 403)
        self.assertEqual(submit(self.client, path, {**body, "parent_id": other.pk}).status_code, 403)
        self.assertEqual(submit(self.client, path, {**body, "parent_id": self.dept.pk}).status_code, 204)
        limited = GrantRule("hr.department.action.create", "DEPT", fields=tuple(
            FieldRule("hr.department.field." + key, can_write=True) for key in ("name", "code")))
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, menus=("hr.department.menu.manage",),
                               grants=(view, limited))
        self.assertFalse(self.client.get(path, {"hierarchy": 1}).json()["capabilities"]["can_create"])
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, menus=("hr.department.menu.manage",),
                               grants=(view, create))
        # 另一角色可全局写名称和编码，只够建顶级部门；不能把本部门的上级字段写权拼到其他部门。
        global_role = create_role(actor=self.actor, catalog=catalog, code="dept_root", name="顶级建档")
        global_create = GrantRule("hr.department.action.create", "ALL", fields=tuple(
            FieldRule("hr.department.field." + key, can_write=True) for key in ("name", "code")))
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=global_role.pk, menus=(), grants=(global_create,))
        assign_role(actor=self.actor, catalog=catalog, role_id=global_role.pk, user_id=user.pk)
        after = self.client.get(path, {"hierarchy": "create"}).json()
        self.assertTrue(after["capabilities"]["can_create_root"])
        self.assertFalse(next(row["can_create_child"] for row in after["results"] if row["id"] == other.pk))

        # 仅授予名称和上级字段时，系统可自动取号，手工指定编码仍须另有写权。
        assign_auto = GrantRule("hr.department.action.create", "DEPT", fields=tuple(
            FieldRule("hr.department.field." + key, can_write=True) for key in ("name", "parent_id")))
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=global_role.pk, menus=(), grants=())
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, menus=("hr.department.menu.manage",),
                               grants=(view, assign_auto))
        options = self.client.get(path, {"hierarchy": "create"}).json()
        self.assertTrue(next(row["can_create_child"] for row in options["results"] if row["id"] == self.dept.pk))
        data = {"name": "场控组", "parent_id": self.dept.pk}
        self.assertEqual(submit(self.client, path, {**data, "code": "MANUAL"}).status_code, 403)
        self.assertEqual(submit(self.client, path, data).status_code, 204)
        self.assertEqual(Department.objects.get(name="场控组").code, "D0002")

    def test_roster_lifecycle_does_not_overwrite_previous_assignment(self):
        today = timezone.localdate()
        hired = today - timedelta(days=50)
        job = hire_employee(full_name="测试姓名", hired_on=hired,
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="PROBATION"))
        row = job.assignments.get()
        self.assertEqual(self.command("positions", self.pos.pk, "delete"), 400)
        self.assertEqual(self.command("employees", row.pk, "edit", {"full_name":"更正姓名"}), 204)
        self.assertEqual(self.command("employees", row.pk, "regularize", {"effective_on":(hired+timedelta(days=10)).isoformat()}), 204)
        new_pos = Position.objects.create(department=self.dept, code="NEW", name="新岗位")
        active = job.assignments.get(valid_to__isnull=True)
        change = {"effective_on":(hired+timedelta(days=20)).isoformat(), "position_id":new_pos.pk, "department_id":self.dept.pk}
        self.assertEqual(self.command("employees", active.pk, "transfer", change), 204)
        last = job.assignments.get(valid_to__isnull=True)
        self.assertEqual(self.command("employees", last.pk, "leave", {"left_on":(today-timedelta(days=2)).isoformat()}), 204)
        self.assertEqual(self.client.get("/api/hr/employees/").json()["count"], 0)
        left = self.client.get("/api/hr/employees/", {"employment_state":"left"}).json()["results"]
        self.assertEqual([item["id"] for item in left], [last.pk])
        self.assertEqual(self.command("employees", last.pk, "rehire", {"hired_on":today.isoformat(),
                         "department_id":self.dept.pk,"position_id":self.pos.pk,"employment_type_code":"REGULAR"}), 204)
        self.assertEqual(self.client.get("/api/hr/employees/").json()["count"], 1)
        self.assertEqual(Employment.objects.filter(employee_id=job.employee_id).count(), 2)
        self.assertEqual(Assignment.objects.filter(employment=job).count(), 3)

    def test_transfer_requires_authorization_for_both_departments(self):
        target = Department.objects.create(code="OTHER", name="其他部门")
        post = Position.objects.create(code="OTHERPOS", name="目标岗位", department=target)
        today = timezone.localdate()
        job = hire_employee(full_name="测试调岗", hired_on=today - timedelta(days=5),
                            assignment=AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR"))
        catalog = get_catalog()
        reader = User.objects.create_user("limited_hr_staff", PASSWORD, must_change_password=False)
        role = create_role(actor=self.actor, catalog=catalog, code="limited_hr", name="单部门人事")
        grants = (
            GrantRule("hr.department.action.view", "ALL"), GrantRule("hr.position.action.view", "ALL"),
            GrantRule("hr.employee.action.view", "CUSTOM", (self.dept.pk,), (FieldRule("hr.employee.field.left_on", "PLAIN"),)),
            GrantRule("hr.employee.action.transfer", "CUSTOM", (self.dept.pk,), tuple(
                FieldRule(f"hr.employee.field.{key}", "HIDDEN", True) for key in ("department_id", "position_id", "effective_on")
            )),
        )
        replace_authorizations(actor=self.actor, catalog=catalog, role_id=role.pk, grants=grants)
        assign_role(actor=self.actor, catalog=catalog, role_id=role.pk, user_id=reader.pk)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code, 200)
        row = job.assignments.get()
        self.assertEqual(self.command("employees", row.pk, "transfer", {
            "department_id": target.pk, "position_id": post.pk, "effective_on": today.isoformat(),
        }), 403)
        row.refresh_from_db()
        self.assertIsNone(row.valid_to)
