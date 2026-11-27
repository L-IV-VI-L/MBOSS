"""核对原图项目业绩的事实来源、主播跳号名次、岗位过滤和跨系统读取权限。"""
from decimal import Decimal
from datetime import timedelta

from django.test import TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.services.project_achievements import live_hours
from apps.hr.tests.achievement_report_data import seed_achievement_report
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.pm.models import MetricCapture
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ProjectAchievementTests(MonthlyRoiFixtures, TestCase):
    url="/api/hr/achievements/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # 共用月度来源样本，但查询不要求员工已绑定绩效方案。
        seed=cls()
        seed.segment(1,"6000","2000")
        seed.segment(2,"12000","6000")
        cls.admin=User.objects.create_superuser("ach-report-admin",PASSWORD,must_change_password=False)
        synchronize_catalog(get_catalog(),publish_workbench=True,enable_workbench=True)
        cls.config=seed_achievement_report(seed,cls.admin,get_catalog())

    def setUp(self):
        self.assertEqual(sign_in(self.client,"browser_achievements",self.config["MBOSS_E2E_ACHIEVEMENT_PASSWORD"]).status_code,200)
        self.query={"period_month":"2026-11","project_id":self.room.project_id}

    def results(self, **params):
        response = self.client.get(self.url, self.query | params)
        self.assertEqual(response.status_code,200,response.content)
        return response.json()["results"]

    def test_rank_is_before_job_filter_and_attendance_uses_correct_units(self):
        rows={r["employee_name"]:r for r in self.results()}
        first, tied, third = (rows[n] for n in ("测试主播","并列主播","专场主播样例"))
        self.assertEqual((first["rank"],tied["rank"],third["rank"]),(1,1,3))
        self.assertEqual(Decimal(first["personal_gsv"]),Decimal("18000"))
        self.assertEqual(Decimal(first["roi"]),Decimal("2.25"))
        self.assertEqual((first["attendance"],tied["attendance"]),("1.00 小时（项目参播）","1.50 小时（项目参播）"))
        manager=rows["测试经理"]
        self.assertEqual(manager["attendance"],"18 日（个人整月计薪）")
        self.assertNotIn("rank",manager)
        selected=self.results(position_id=self.config["MBOSS_E2E_ACHIEVEMENT_POSITION"])
        self.assertEqual([(r["employee_name"],r["rank"]) for r in selected],[("专场主播样例",3)])
        all_projects=self.results(project_id=self.projects[1].pk)
        self.assertEqual([r["attendance"] for r in all_projects if r["employee_name"]=="测试经理"],
                         ["18 日（个人整月计薪）"])

    def test_historical_position_names_use_the_monthly_roster_and_preserve_project_rank(self):
        from apps.hr.models import Assignment, Position
        from apps.hr.services.employment import AssignmentDetails, transfer_assignment

        url = self.url+"options/position-names/"
        position = Position.objects.get(pk=self.config["MBOSS_E2E_ACHIEVEMENT_POSITION"])
        job = Assignment.objects.get(position=position).employment
        # 同一岗位档案月中更名。两段任职保留各自名称，按任一段都能查到同一份月度业绩。
        position.name = "巡场主播"
        position.save(update_fields=["name"])
        transfer_assignment(employment_id=job.pk, effective_on=self.start.date().replace(day=18),
                            assignment=AssignmentDetails(position.department_id, employment_type_code="REGULAR",
                                                         position_id=position.pk))
        response = self.client.get(url,self.query)
        self.assertEqual(response.status_code,200,response.content)
        self.assertIn("no-store",response["Cache-Control"])
        names = response.json()["results"]
        self.assertEqual(sorted(set(names)),names)
        self.assertTrue({"驻场主播（旧岗）","巡场主播","专场主播"} <= set(names))
        self.assertEqual(self.client.get(url,self.query|{"period_month":"2019-01"}).json()["count"],0)
        self.assertNotIn("驻场主播（旧岗）",self.client.get(url,self.query|{"project_id":self.projects[1].pk}).json()["results"])
        self.assertEqual(self.client.get(url,self.query|{"page_size":1,"page":2}).json()["results"],names[1:2])
        for name in ("专场主播","巡场主播"):
            row, = self.results(position_name=name)
            self.assertEqual((row["employee_name"],row["rank"]),("专场主播样例",3))
            self.assertEqual(set(row["positions"].split("、")),{"专场主播","巡场主播"})
        legacy, = self.results(position_name="驻场主播（旧岗）")
        self.assertEqual((legacy["employee_name"],legacy["rank"]),("并列主播",1))
        self.assertEqual(self.results(position_name="巡场"),[])
        for extra in ({"position_id":position.pk}, {"position_name":" "}, {"position_name":"名"*65}):
            response = self.client.get(self.url,self.query|{"position_name":"专场主播"}|extra)
            self.assertEqual(response.status_code,400)
        self.assertEqual(self.client.get(url,self.query|{"project_id":999999}).status_code,403)

    def test_position_name_from_unreadable_assignment_does_not_enter_options_or_results(self):
        from apps.hr.models import Assignment
        from apps.hr.services.employment import AssignmentDetails, transfer_assignment
        from apps.org.models import Department

        outside = Department.objects.create(code="ACH-OTHER", name="样本其他部门")
        assignment = Assignment.objects.get(position_id=self.config["MBOSS_E2E_ACHIEVEMENT_POSITION"])
        transfer_assignment(employment_id=assignment.employment_id, effective_on=self.start.date().replace(day=18),
                            assignment=AssignmentDetails(outside.pk,"范围外任职","REGULAR"))
        response = self.client.get(self.url+"options/position-names/",self.query)
        self.assertEqual(response.status_code,200)
        self.assertNotIn("范围外任职",response.json()["results"])
        self.assertEqual(self.results(position_name="范围外任职"),[])
        row, = self.results(position_name="专场主播")
        self.assertEqual(row["positions"],"专场主播")

    def test_incomplete_gsv_is_unranked_and_overlap_hours_count_once(self):
        # 模拟已确认的原读数与归因无法相互核实，不能报成零或仍然参加排名。
        MetricCapture.objects.filter(source_record_key="person-2").update(gsv=Decimal("5"))
        rows={r["employee_name"]:r for r in self.results()}
        self.assertIsNone(rows["测试主播"].get("rank"))
        self.assertIsNone(rows["测试主播"].get("personal_gsv"))
        self.assertEqual(rows["测试主播"]["attendance"],"1.00 小时（项目参播）")
        self.assertEqual((rows["并列主播"]["rank"],rows["专场主播样例"]["rank"]),(1,2))
        from types import SimpleNamespace
        segment=lambda a,b:SimpleNamespace(joined_at=self.start+timedelta(minutes=a),left_at=self.start+timedelta(minutes=b))
        self.assertEqual(live_hours([segment(0,60),segment(30,90),segment(0,15)]),"1.50")

    def test_only_confirmed_hr_corrections_change_the_value_and_unit_across_projects(self):
        from apps.hr.models import AttendanceMonth
        from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month

        original = AttendanceMonth.objects.get(employment=self.manager)
        correction = record_attendance_month(
            employee_id=self.manager.employee_id, employment_id=self.manager.pk,
            period_month=original.period_month, source=AttendanceSource("MANUAL", "ach-manager", "2"),
            supersedes_id=original.pk, adjustment_reason="按核定小时更正出勤",
            unit_code="HOUR", required_units="160", credited_units="141.5",
        )

        def manager_attendance(project):
            return next(row["attendance"] for row in self.results(project_id=project.pk)
                        if row["employee_name"] == "测试经理")

        self.assertEqual(manager_attendance(self.projects[0]), "18 日（个人整月计薪）")
        confirm_attendance_month(correction.pk)
        for project in self.projects:
            self.assertEqual(manager_attendance(project), "141.5 小时（个人整月计薪）")

    def test_missing_amount_and_attendance_source_grants_hide_amounts_rank_and_hr_units(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        dept=self.room.project.department
        user=create_operator(admin=self.admin,catalog=get_catalog(),username="ach-hours",password=PASSWORD,
            department=dept,department_ids=(dept.pk,),menus=("hr.achievement",),
            rights={code:"view" for code in ("hr.achievement","hr.employee","pm.project","pm.member",
                                             "pm.project_room","pm.live_session","pm.participant")})
        self.assertEqual(sign_in(self.client,user.username).status_code,200)
        rows={r["employee_name"]:r for r in self.results()}
        self.assertEqual(rows["测试主播"]["attendance"],"1.00 小时（项目参播）")
        self.assertNotIn("attendance",rows["测试经理"])
        for row in rows.values():
            self.assertNotIn("rank",row)
            self.assertNotIn("personal_gsv",row)
            self.assertNotIn("roi",row)
        self.assertEqual(self.client.get(self.url+"options/positions/").status_code,403)
        # 可读报表和任职名称时，查旧名无需额外授予岗位目录权限。
        self.assertIn("驻场主播（旧岗）", self.client.get(self.url+"options/position-names/",self.query).json()["results"])
        self.assertEqual([r["employee_name"] for r in self.results(position_name="驻场主播（旧岗）")], ["并列主播"])

    def test_hidden_assignment_or_report_position_blocks_history_filter_and_options(self):
        from apps.core.tests.workbench_role_fixtures import create_operator
        dept = self.room.project.department
        for resource in ("hr.employee","hr.achievement"):
            name = "ach-limited-"+resource.split(".")[1]
            fields = {"employee_id","full_name","hired_on","left_on","effective_on"} if resource=="hr.employee" else {
                "project_name","employee_name","roles"}
            create_operator(admin=self.admin,catalog=get_catalog(),username=name,password=PASSWORD,
                department=dept,department_ids=(dept.pk,),menus=("hr.achievement",),
                rights={key:"view" for key in ("hr.achievement","hr.employee","pm.project","pm.member","pm.project_room")},
                read_fields={resource:fields})
            sign_in(self.client,name)
            self.assertFalse(self.client.get(self.url+"options/projects/").json()["can_filter_position_name"])
            self.assertEqual(self.client.get(self.url+"options/position-names/",self.query).status_code,403)
            self.assertEqual(self.client.get(self.url,self.query|{"position_name":"驻场主播（旧岗）"}).status_code,403)

    def test_options_filters_and_sources_respect_ordinary_permissions(self):
        self.assertEqual(self.client.get(self.url+"options/projects/").json()["count"],2)
        self.assertEqual(self.client.get(self.url, self.query|{"project_id":999999}).status_code,403)
        self.assertEqual(self.client.get(self.url, self.query|{"period_month":"2026-13"}).status_code,400)
        self.assertEqual(self.client.get(self.url, self.query|{"unknown":"1"}).status_code,400)
        unrelated=User.objects.create_user("ach-no-access",PASSWORD,must_change_password=False)
        sign_in(self.client,unrelated.username)
        self.assertEqual(self.client.get(self.url,self.query).status_code,403)
        self.assertEqual(self.client.get(self.url+"options/projects/").status_code,403)
