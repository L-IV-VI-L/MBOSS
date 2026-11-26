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

    def test_options_filters_and_sources_respect_ordinary_permissions(self):
        self.assertEqual(self.client.get(self.url+"options/projects/").json()["count"],2)
        self.assertEqual(self.client.get(self.url, self.query|{"project_id":999999}).status_code,403)
        self.assertEqual(self.client.get(self.url, self.query|{"period_month":"2026-13"}).status_code,400)
        self.assertEqual(self.client.get(self.url, self.query|{"unknown":"1"}).status_code,400)
        unrelated=User.objects.create_user("ach-no-access",PASSWORD,must_change_password=False)
        sign_in(self.client,unrelated.username)
        self.assertEqual(self.client.get(self.url,self.query).status_code,403)
        self.assertEqual(self.client.get(self.url+"options/projects/").status_code,403)
