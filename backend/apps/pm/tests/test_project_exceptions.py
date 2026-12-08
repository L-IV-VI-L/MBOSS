"""用独立业务岗位验证项目异常的来源、转派、退回、复盘、越权与请求重发。"""
from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import (Client as Brand, LiveRoom, LiveSession, MonthlyMetric, MonthlyTarget, Project, ProjectException, ProjectHealthRequest, ProjectMember,
                            ProjectRoom, Shift)
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ProjectExceptionTests(TestCase):
    base = "/api/pm/project-exceptions/"

    @classmethod
    def setUpTestData(cls):
        catalog = get_catalog()
        admin = User.objects.create_superuser("ex_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        now = timezone.now()
        day = timezone.localdate()
        start = day - timedelta(days=125)
        cls.month = day.strftime("%Y-%m")
        dept = Department.objects.create(code="OPS-EX", name="直播代运营")
        client = Brand.objects.create(client_code="OPS-EX-C", code_month=start.replace(day=1),
            sequence_no=1, name="异常验收品牌", create_request_key="OPS-EX-C", create_request_fingerprint="c"*64)
        cls.project = Project.objects.create(project_code="OPS-EX", code_month=start.replace(day=1), sequence_no=1,
            name="直播代运营验收", starts_on=start, department=dept, client=client, create_request_key="OPS-EX",
            create_request_fingerprint="p"*64)
        version = cls.project.versions.create(revision_no=1, department=dept, department_name_snapshot=dept.name,
            project_name_snapshot=cls.project.name, project_status_code=cls.project.status_code,
            effective_from_at=now-timedelta(days=125), recorded_at=now)
        room = ProjectRoom.objects.create(project=cls.project, room=LiveRoom.objects.create(room_code="EX-R",name="品牌直播"),
            valid_from=start,status_code="CONFIRMED",confirmed_at=now)
        cls.shift = Shift.objects.create(project_room=room, project_version=version, shift_key="EX-S", shift_code="A",
            business_date=day, planned_start_at=now, planned_end_at=now+timedelta(hours=1), last_changed_at=now)
        cls.users, cls.members = {}, {}
        for role, extra in (("PROJECT_LEAD","create assign"), ("CONTROL","feedback"), ("MANAGER","review"),
                            ("PEER","feedback review")):
            rights = {"pm.project_exception": "view " + extra, "pm.project":"view", "pm.member":"view", "hr.employee":"view",
                      "pm.shift":"view", "pm.project_room":"view"}
            if role == "PROJECT_LEAD":
                rights.update({"pm.live_session":"view create","pm.month_metric":"view","pm.monthly_target":"view"})
            user = create_operator(admin=admin, catalog=catalog, username="ex_" + role.lower(),
                password=PASSWORD, department=dept, department_ids=(dept.pk,), menus=("pm.project_exception",), rights=rights)
            cls.users[role] = user
            employee = hire_employee(full_name=role, employee_no="EX-" + role,
                hired_on=start, assignment=AssignmentDetails(dept.pk, role, Assignment.EmploymentType.REGULAR)).employee
            Employee.objects.filter(pk=employee.pk).update(account=user)
            if role != "PEER":
                cls.members[role] = ProjectMember.objects.create(project=cls.project,employee=employee,
                    project_room=room if role == "CONTROL" else None, role_code=role, role_name_snapshot=role,
                    valid_from=start,status_code="CONFIRMED",confirmed_at=now)
        cls.health = ProjectHealthRequest.objects.create(project=cls.project, source_version=version, proposed_code="YELLOW",
            reason="连续三班投放回报下滑", request_key="ex-health", submit_member=cls.members["PROJECT_LEAD"],
            submitted_by=cls.users["PROJECT_LEAD"])

    def setUp(self):
        self.clients = {}
        for role, user in self.users.items():
            client = Client()
            self.assertEqual(sign_in(client, username=user.username, password=PASSWORD).status_code, 200)
            self.clients[role] = client
        self.form = {"project_id":self.project.pk,"month":self.month,"source_type":"SHIFT","source_id":self.shift.pk,
                     "title":"晚班投放回报低","description":"当班 ROI 低于合同目标，需调整投放。"}

    def post(self, role, path, data, key="key", expected=200):
        result = self.clients[role].post(self.base + path, data, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(result.status_code, expected, result.content)
        return result.json()

    def test_return_rework_close_and_retry(self):
        item = self.post("PROJECT_LEAD", "", self.form)
        pk = item["id"]
        self.assertEqual(self.post("PROJECT_LEAD", "", self.form)["id"], pk)
        self.post("PROJECT_LEAD", "", self.form | {"title":"另一件事"}, expected=400)
        form = {"revision":1,"assignee_id":self.members["CONTROL"].pk, "due_on":self.shift.business_date.isoformat(),
                "note":"下一班调整投放预算"}
        self.assertEqual(self.post("PROJECT_LEAD", f"{pk}/assign/", form)["status"], "ASSIGNED")
        self.post("PROJECT_LEAD", f"{pk}/assign/", form)
        self.post("PROJECT_LEAD", f"{pk}/assign/", form, key="stale", expected=400)
        feedback = {"revision":2,"note":"已调整预算","evidence":"班次报表回报由一提高至二","verification_shift_id":self.shift.pk}
        self.post("PEER", f"{pk}/feedback/", feedback, expected=403)
        self.post("CONTROL", f"{pk}/feedback/", feedback)
        decision = {"revision":3, "decision":"RETURN", "note":"再验证一场", "evidence":"需观察波动"}
        self.post("PEER", f"{pk}/review/", decision, expected=403)
        self.post("MANAGER", f"{pk}/review/", decision)
        self.post("CONTROL", f"{pk}/feedback/", feedback | {"revision":4,"evidence":"已补核下一场"}, key="again")
        close = decision | {"revision":5,"decision":"CLOSE","evidence":"复盘原单与目标相符"}
        self.post("MANAGER", f"{pk}/review/", close, key="close")
        self.post("MANAGER", f"{pk}/review/", close, key="close")
        detail = self.clients["CONTROL"].get(self.base+f"{pk}/").json()
        self.assertEqual((detail["status"],detail["actions"],detail["revision"]),("CLOSED",[],6))
        self.assertEqual([event["action"] for event in detail["events"]],["CREATE","ASSIGN","FEEDBACK","RETURN","FEEDBACK","CLOSE"])
        self.assertEqual(detail["events"][2]["verification_shift_id"], self.shift.pk)
        response = self.clients["PROJECT_LEAD"].get(self.base, {"project_id":self.project.pk,"month":self.month,"status":"CLOSED"})
        self.assertEqual(response.json()["count"],1)

    def test_today_work_follows_individual_duties_and_stops_after_close(self):
        """同一单随分派、反馈和复盘更换岗位，无项目成员身份的同部门读者看不到待办。"""
        def work(role):
            response = self.clients[role].get("/api/pm/today-work/", {"sources":"exception"})
            self.assertEqual(response.status_code,200,response.content)
            return response.json()["results"]
        pk = self.post("PROJECT_LEAD", "", self.form)["id"]
        self.assertEqual(work("MANAGER")[0]["state"], "待分派")
        self.assertEqual(work("PEER"), [])
        self.post("PROJECT_LEAD", f"{pk}/assign/", {"revision":1, "assignee_id":self.members["CONTROL"].pk,
            "due_on":self.shift.business_date.isoformat(), "note":"核实投放"})
        self.assertEqual(work("CONTROL")[0]["state"], "今日到期")
        self.assertEqual(work("MANAGER")[0]["id"],pk)
        ProjectException.objects.filter(pk=pk).update(due_on=self.shift.business_date-timedelta(days=1))
        self.assertEqual(work("CONTROL")[0]["state"], "已逾期")
        self.post("CONTROL", f"{pk}/feedback/", {"revision":2, "note":"已调整", "evidence":"已核对"})
        self.assertEqual(work("CONTROL"), [])
        self.assertEqual(work("MANAGER")[0]["owner"], "待我复盘")
        self.post("MANAGER", f"{pk}/review/", {"revision":3, "decision":"CLOSE", "note":"已复盘", "evidence":"核对原单"})
        self.assertEqual(work("MANAGER"), [])

    def test_today_work_uses_finished_shifts_and_confirmed_goals(self):
        """已排未播、关联实播、撤销班次与有效目标草稿应区分，缺额不假定为零。"""
        now = timezone.now()
        today = timezone.localdate(now)
        month = today.replace(day=1)
        path="/api/pm/today-work/"
        lead=self.clients["PROJECT_LEAD"]
        shift=self.shift
        Shift.objects.filter(pk=shift.pk).update(status_code="PUBLISHED", planned_start_at=now-timedelta(hours=2),
                                                  planned_end_at=now-timedelta(hours=1))
        def tasks(source):
            result=lead.get(path,{"sources":source})
            self.assertEqual(result.status_code,200,result.content)
            return result.json()["results"]
        self.assertEqual([(r["id"],r["can_fill"]) for r in tasks("shift")],[(shift.pk,True)])
        LiveSession.objects.create(planned_shift=shift, project_room=shift.project_room, project_version=shift.project_version,
            session_key="today-shift", business_date=today, actual_start_at=now-timedelta(hours=2))
        self.assertEqual(tasks("shift"),[])
        target=dict(project=self.project, period_month=month, submitted_on=today, original_budget_payload={})
        MonthlyTarget.objects.create(**target, revision_no=1, target_gsv=1000, status_code="CONFIRMED",confirmed_at=now)
        MonthlyTarget.objects.create(**target, revision_no=2, target_gsv=1)
        self.assertEqual(tasks("target"),[])
        row=MonthlyMetric.objects.create(project=self.project, project_version=shift.project_version, period_month=month,
            source_system_code="TEST",source_record_key="TODAY",source_version_key="1",source_line_key="GSV",
            input_manifest={},input_manifest_digest="a"*64,status_code="CONFIRMED",confirmed_at=now,
            final_gsv=1,gsv_confirmation_note="品牌已核")
        item=tasks("target")[0]
        self.assertEqual(item["id"],row.pk)
        self.assertIn("0.10%",item["title"])
        self.assertIsNotNone(item["source_at"])
        self.assertEqual(self.clients["CONTROL"].get(path,{"sources":"target"}).json()["count"],0)
        MonthlyMetric.objects.filter(pk=row.pk).update(gsv_confirmation_note="")
        self.assertEqual(tasks("target"),[])

    def test_options_health_source_and_revoke(self):
        lead = self.clients["PROJECT_LEAD"]
        options = lead.get(self.base+"options/",{"project_id":self.project.pk,"month":self.month}).json()
        self.assertEqual({(r["type"], r["id"]) for r in options["sources"]}, {("HEALTH",self.health.pk),("SHIFT",self.shift.pk)})
        self.assertTrue(options["projects"][0]["can_create"])
        self.post("PROJECT_LEAD", "", self.form | {"source_id": self.shift.pk+10}, expected=403)
        self.post("PROJECT_LEAD", "", self.form | {"month":"1999-01"},expected=400)
        pk = self.post("PROJECT_LEAD", "", self.form | {"source_type":"HEALTH","source_id":self.health.pk})["id"]
        query = {"project_id":self.project.pk, "month":self.month, "source_type":"HEALTH", "source_id":self.health.pk}
        self.assertEqual([row["id"] for row in lead.get(self.base, query).json()["results"]], [pk])
        self.assertEqual(lead.get(self.base, query | {"source_type":"SHIFT","source_id":self.shift.pk}).json()["count"], 0)
        self.assertEqual(lead.get(self.base, {"source_id":self.health.pk}).status_code, 400)
        candidates = lead.get(self.base + "options/",{"exception_id":pk}).json()["assignees"]
        self.assertIn(self.members["CONTROL"].pk,{row["id"] for row in candidates})
        self.post("PROJECT_LEAD",f"{pk}/assign/",{"revision":1,"assignee_id":self.members["CONTROL"].pk,
                  "due_on":self.shift.business_date.isoformat(),"note":"核实投放"})
        ProjectMember.objects.filter(pk=self.members["CONTROL"].pk).update(valid_to=timezone.localdate())
        self.post("CONTROL",f"{pk}/feedback/",{"revision":2,"note":"完成","evidence":"已发凭证"},expected=403)
        self.assertEqual(ProjectException.objects.get(pk=pk).status,"ASSIGNED")

    def test_manager_cannot_review_own_feedback_and_read_only_projection(self):
        peer = self.users["PEER"]
        manager = ProjectMember.objects.create(project=self.project, employee=Employee.objects.get(account=peer),
            role_code="MANAGER", role_name_snapshot="代班经理", valid_from=self.project.starts_on,
            status_code="CONFIRMED", confirmed_at=timezone.now())
        pk = self.post("PROJECT_LEAD", "", self.form)["id"]
        self.post("PROJECT_LEAD", f"{pk}/assign/", {"revision":1, "assignee_id":manager.pk,
            "due_on":self.shift.business_date.isoformat(), "note":"核对直播效果"})
        self.post("PEER", f"{pk}/feedback/", {"revision":2, "note":"已核实", "evidence":"两班结果已对照"})
        outcome = {"revision":3, "decision":"CLOSE", "note":"复核通过", "evidence":"已核对经营日报"}
        self.post("PEER", f"{pk}/review/", outcome, expected=403)
        self.post("MANAGER", f"{pk}/review/", outcome)
        reader = create_operator(admin=User.objects.get(username="ex_admin"),catalog=get_catalog(),username="ex_reader",
            password=PASSWORD,department=self.project.department,department_ids=(self.project.department_id,),
            menus=("pm.project_exception",),rights={"pm.project_exception":"view"},
            read_fields={"pm.project_exception":{"title"}})
        client = Client()
        self.assertEqual(sign_in(client,username=reader.username,password=PASSWORD).status_code,200)
        detail = client.get(self.base+f"{pk}/").json()
        self.assertEqual(detail["actions"],[])
        self.assertNotIn("source_id",detail)
        self.assertNotIn("status",detail)
        self.assertTrue(all("note" not in event and "actor" not in event for event in detail["events"]))
        self.assertEqual(client.get(self.base+"options/").json()["projects"],[])
        self.assertEqual(client.get(self.base,{"status":"CLOSED"}).status_code,403)

    def test_older_issue_can_verify_today_but_cannot_use_future_or_cancelled_shift(self):
        now = timezone.now()
        def shift(code, at, cancelled=False):
            return Shift.objects.create(project_room=self.shift.project_room, project_version=self.shift.project_version,
                shift_key="EX-" + code, shift_code=code, business_date=timezone.localdate(at), planned_start_at=at,
                planned_end_at=at+timedelta(hours=1), last_changed_at=now,
                status_code=Shift.Status.CANCELLED if cancelled else Shift.Status.PUBLISHED,
                cancel_reason="场次撤销" if cancelled else None)

        old = shift("B", now-timedelta(days=95))
        cancelled = shift("C", now-timedelta(hours=3), cancelled=True)
        future = shift("D", now+timedelta(days=1))
        pk = self.post("PROJECT_LEAD", "", self.form | {"month":old.business_date.strftime("%Y-%m"),"source_id":old.pk})["id"]
        self.post("PROJECT_LEAD", f"{pk}/assign/", {"revision":1, "assignee_id":self.members["CONTROL"].pk,
            "due_on":self.shift.business_date.isoformat(), "note":"长期跟进本品牌转化"})
        options = self.clients["CONTROL"].get(self.base+"options/",{"exception_id":pk}).json()["verification_shifts"]
        self.assertEqual({row["id"] for row in options},{old.pk,self.shift.pk})
        body = {"revision":2, "note":"已核对三个月后班次","evidence":""}
        for other in (future, cancelled):
            self.post("CONTROL", f"{pk}/feedback/", body | {"verification_shift_id":other.pk}, expected=400)
        self.post("CONTROL", f"{pk}/feedback/", body | {"verification_shift_id":self.shift.pk})
