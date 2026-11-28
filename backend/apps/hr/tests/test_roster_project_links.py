"""在员工详情和项目写入口核对同一份项目经历、批量事务及十个品牌上限。"""
from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client as BrandClient, LiveRoom, Project, ProjectMember, ProjectRoom
from apps.pm.services.member_limits import ProjectLimitReached
from apps.pm.services.operations import record_project_member
from apps.pm.services.project_lifecycle import replace_project_roster
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RosterProjectLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("link-hr", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        cls.dept = Department.objects.create(code="LINK", name="项目关联部门")
        cls.today = timezone.localdate()
        cls.job = hire_employee(full_name="项目关联经办样例", employee_no="LINK-E", hired_on=cls.today-timedelta(days=3),
                                assignment=AssignmentDetails(cls.dept.pk, employment_type_code="REGULAR"))
        cls.url = f"/api/hr/employees/{cls.job.assignments.get().pk}/project-links/"
        client = BrandClient.objects.create(client_code="LINK", code_month=cls.today.replace(day=1),
            sequence_no=1, create_request_key="link-client", create_request_fingerprint="a"*64, name="关联客户")
        cls.projects = [Project.objects.create(client=client, department=cls.dept, project_code=f"LINK-{n}",
            code_month=cls.today.replace(day=1), sequence_no=n, create_request_key=f"link-{n}",
            create_request_fingerprint="a"*64, name=f"关联品牌{n:02}", starts_on=cls.today-timedelta(days=5))
            for n in range(1,13)]

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.admin.username).status_code, 200)

    def save(self, *items):
        return submit(self.client, self.url, {"links": list(items)}).status_code

    def manager(self, project):
        return {"project_id": project.pk, "role_code": "MANAGER"}

    def member(self, project, start=None, end=None, **fields):
        return record_project_member(project_id=project.pk, employee_id=self.job.employee_id,
            valid_from=start or self.today, valid_to=end, role_code=fields.pop("role_code","MANAGER"), **fields)

    def room(self, project, key, end=None):
        room = LiveRoom.objects.create(name="房间"+key, room_code=key)
        return ProjectRoom.objects.create(project=project, room=room, valid_from=self.today, valid_to=end,
                                         status_code="CONFIRMED", confirmed_at=timezone.now())

    def test_options_and_batch_share_pm_rows_and_clamp_end_dates(self):
        first, second = self.projects[:2]
        first.ends_on = self.today
        first.save(update_fields=["ends_on"])
        room = self.room(second, "A", self.today+timedelta(days=4))
        options = self.client.get(self.url).json()
        self.assertEqual(options["count"],12)
        self.assertEqual(options["results"][1]["rooms"],[{"id":room.pk, "name":"房间A"}])
        pair = (self.manager(first), {"project_id":second.pk, "project_room_id":room.pk, "role_code":"HOST"})
        self.assertEqual(self.save(*pair),204)
        self.assertEqual(self.save(*pair),204)
        rows = ProjectMember.objects.filter(employee_id=self.job.employee_id).order_by("project_id")
        self.assertEqual(list(rows.values_list("role_code","valid_from","valid_to")),
                         [("MANAGER",self.today,self.today+timedelta(days=1)),("HOST",self.today,room.valid_to)])
        history=self.client.get(self.url.replace("project-links/","projects/")).json()["results"]
        self.assertEqual({p["project_name"] for p in history},{first.name,second.name})

    def test_pending_roster_lists_first_day_project_and_reads_only_visible_confirmed_overlaps(self):
        """同一待入职任用按首日查人，详情另列稍后到岗的安排，保留项目和成员各自的权限。"""
        from apps.core.tests.workbench_role_fixtures import create_operator
        first_day = self.today + timedelta(days=7)
        job = hire_employee(full_name="待入职人员", employee_no="LINK-PENDING", hired_on=first_day,
                            assignment=AssignmentDetails(self.dept.pk, employment_type_code="REGULAR"))
        assignment = job.assignments.get()
        visible, later, expired, hidden, draft = self.projects[:5]
        outside = Department.objects.create(code="OTHER-PENDING", name="其他项目部门")
        Project.objects.filter(pk=hidden.pk).update(department=outside)
        for project, start, end in ((visible, self.today, None), (later, first_day+timedelta(days=2), None),
                                    (expired, self.today, first_day), (hidden, first_day, None), (draft, first_day, None)):
            relation = record_project_member(project_id=project.pk, employee_id=job.employee_id, role_code="MANAGER",
                                             valid_from=start, valid_to=end)
            if project == draft:
                ProjectMember.objects.filter(pk=relation.pk).update(status_code="DRAFT", confirmed_at=None)
        operator = create_operator(admin=self.admin, catalog=get_catalog(), username="pending_hr", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), menus=("hr.employee",),
            rights={"hr.employee":"view", "pm.project":"view", "pm.member":"view create"})
        self.assertEqual(sign_in(self.client, username=operator.username).status_code, 200)
        path = "/api/hr/employees/"
        record = f"{path}{assignment.pk}/"
        for project, count in ((visible,1), (later,0), (expired,0), (draft,0)):
            self.assertEqual(self.client.get(path, {"employment_state":"pending","project_id":project.pk}).json()["count"], count)
        detail = self.client.get(record).json()
        self.assertEqual(detail["projects_for_assignment"], assignment.pk)
        self.assertIs(detail["can_link_projects"], False)
        result = self.client.get(record+"projects/").json()
        self.assertEqual(result["count"], 2)
        self.assertEqual([(r["project_id"],r["starts_on"]) for r in result["results"]],
                         [(later.pk, (first_day+timedelta(days=2)).isoformat()), (visible.pk, first_day.isoformat())])
        self.assertEqual(self.client.get(record+"project-links/").status_code, 403)
        self.assertEqual(submit(self.client, record+"project-links/", {"links":[self.manager(expired)]}).status_code, 403)
        # 人员部门同样参与查询范围，只能看项目也不能越过员工档案入口。
        job.assignments.filter(pk=assignment.pk).update(department=outside)
        self.assertEqual(self.client.get(record+"projects/").status_code, 403)
        self.assertEqual(self.client.get(record).status_code, 403)

    def test_tenth_allowed_eleventh_rolls_back_all_and_compatible_roles_share_quota(self):
        for project in self.projects[:9]:
            self.member(project)
        tenth, extra = self.projects[9:11]
        self.assertEqual(self.save(self.manager(tenth),self.manager(extra)),409)
        self.assertEqual(ProjectMember.objects.count(),9)
        self.assertEqual(self.save(self.manager(tenth)),204)
        for key in ("A","B"):
            room = self.room(tenth, key)
            self.assertEqual(self.save({"project_id":tenth.pk,"project_room_id":room.pk,"role_code":"HOST"}),204)
        self.assertEqual(self.save(self.manager(extra)),409)
        with self.assertRaises(ProjectLimitReached):
            self.member(extra)
        with self.assertRaises(ProjectLimitReached):
            replace_project_roster(project_id=extra.pk, effective_on=self.today, leader_id=self.job.employee_id,
                                   host_ids=(self.job.employee_id,), change_reason="更新名单")
        self.assertFalse(extra.members.exists())

    def test_capacity_checks_future_overlap_and_releases_on_exclusive_end(self):
        cutoff = self.today+timedelta(days=3)
        for project in self.projects[:9]:
            self.member(project)
        self.member(self.projects[9], start=cutoff)
        self.member(self.projects[10], end=cutoff)
        with self.assertRaises(ProjectLimitReached):
            self.member(self.projects[11], start=cutoff)
        self.assertEqual(ProjectMember.objects.count(),11)

    def test_invalid_project_or_room_never_leaves_partial_writes(self):
        first, second = self.projects[:2]
        room = self.room(first,"A")
        self.assertEqual(self.save(self.manager(first),{"project_id":second.pk,"project_room_id":room.pk,"role_code":"HOST"}),403)
        self.assertEqual(self.save(self.manager(first),self.manager(first)),400)
        self.assertEqual(self.save({"project_id":first.pk,"role_code":"HOST"}),400)
        self.assertEqual(self.save(*map(self.manager,self.projects[:11])),400)
        self.assertFalse(ProjectMember.objects.exists())

    def test_department_limited_hr_cannot_select_or_submit_another_departments_project(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        outside = Department.objects.create(code="OUTSIDE", name="范围外部门")
        hidden, visible = self.projects[:2]
        Project.objects.filter(pk=hidden.pk).update(department=outside)
        user = create_operator(admin=self.admin, catalog=get_catalog(), username="hr_link_scoped", password=PASSWORD,
            department=self.dept, department_ids=(self.dept.pk,), menus=("hr.employee",),
            rights={"hr.employee":"view","pm.member":"view create","pm.project":"view"})
        self.assertEqual(sign_in(self.client, username=user.username).status_code,200)
        rows = self.client.get(self.url).json()
        self.assertEqual(rows["count"],11)
        self.assertNotIn(hidden.pk,[p["id"] for p in rows["results"]])
        self.assertEqual(self.save(self.manager(visible),self.manager(hidden)),403)
        self.assertFalse(ProjectMember.objects.exists())
        self.assertEqual(self.save(self.manager(visible)),204)

    def test_closed_or_inactive_sources_and_ungranted_session_are_denied(self):
        ended = self.projects[0]
        ended.status_code = Project.Status.ENDED
        ended.ends_on = self.today
        ended.save(update_fields=["status_code","ends_on"])
        self.assertNotIn(ended.pk,[p["id"] for p in self.client.get(self.url).json()["results"]])
        self.assertEqual(self.save(self.manager(ended)),403)
        reader = User.objects.create_user("links-no-grants", PASSWORD, must_change_password=False)
        self.assertEqual(sign_in(self.client, username=reader.username).status_code,200)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertEqual(self.save(self.manager(self.projects[1])),403)
