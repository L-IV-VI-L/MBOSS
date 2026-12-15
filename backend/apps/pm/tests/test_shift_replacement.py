"""从已发布班次换人，原发布、原实播、复核人及重发版本分别核对。"""
from django.core.exceptions import ValidationError
from django.test import TestCase,override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS,PASSWORD,sign_in,submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.models import LiveParticipant,ProjectMember,ScheduleRelease,Shift
from apps.pm.services.scheduling import review_shift_change
from apps.pm.tests.shift_replacement_data import seed_replacement
from apps.pm.tests import test_workbench_business


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ShiftReplacementTests(TestCase):
    def setUp(self):
        test_workbench_business.WorkbenchBusinessTests.setUp(self)
        self.accounts=seed_replacement(self.admin,self.catalog)
        self.shift=Shift.objects.get(shift_key="TEST-SHIFT-SWAP")
        self.release=ScheduleRelease.objects.get(release_code="TEST-SHIFT-SWAP")
        self.url=f"/api/pm/shifts/{self.shift.pk}/"
        self.swap=self.url+"replace_person/"
        self.old=self.shift.participants.get(role_code="CONTROL").employee_id
        self.new=ProjectMember.objects.filter(project_room=self.shift.project_room,role_code="CONTROL").exclude(employee_id=self.old).get().employee_id
        self.login("ENTRY")

    def login(self,role):
        self.assertEqual(sign_in(self.client,self.accounts["MBOSS_E2E_SWAP_"+role],
                                 self.accounts["MBOSS_E2E_SWAP_"+role+"_PASSWORD"]).status_code,200)

    def post(self,path,data,expected=204):
        response=submit(self.client,path,data)
        self.assertEqual(response.status_code,expected,response.content)

    def test_replacement_excludes_other_shifts_but_not_original_shift(self):
        from django.utils import timezone
        from apps.pm.models import LiveRoom, ProjectRoom
        from apps.pm.services.operations import record_project_member
        from apps.pm.services.scheduling import create_shift

        original = self.shift.project_room
        day = self.shift.business_date
        host = self.shift.participants.get(role_code="HOST").employee_id
        # 原班主播也有场控资格，原班本身不应误判为另一场冲突。
        record_project_member(project_id=original.project_id, project_room_id=original.pk, employee_id=host,
                              role_code="CONTROL", valid_from=day)
        query = {"field": "control_id", "previous_employee_id": self.old}
        before = self.client.get(self.swap, query).json()
        self.assertCountEqual([row["employee_id"] for row in before["results"]], [host, self.new])
        other = ProjectRoom.objects.create(project=original.project, valid_from=day,
            room=LiveRoom.objects.create(room_code="swap-other", name="另一个房间"),
            status_code="CONFIRMED", confirmed_at=timezone.now())
        record_project_member(project_id=original.project_id, project_room_id=other.pk, employee_id=self.new,
                              role_code="HOST", valid_from=day)
        create_shift(project_room_id=other.pk, shift_key="swap-other", business_date=day, shift_code="C",
                     planned_start_at=self.shift.planned_start_at, planned_end_at=self.shift.planned_end_at,
                     participants=[{"employee_id": self.new, "role_code": "HOST"}])
        after = self.client.get(self.swap, query).json()
        self.assertEqual(after["count"], 1)
        self.assertEqual(after["results"][0]["employee_id"], host)
        self.post(self.swap, {"base_revision_no": self.shift.current_revision_no, "previous_employee_id": self.old,
                              "control_id": self.new, "change_reason": "提交时已在其他班次"}, 409)
        self.assertFalse(self.shift.changes.filter(review_status_code="PENDING").exists())

    def test_controller_approval_and_republication_preserve_original_live_person(self):
        crew=self.client.get(self.swap).json()
        self.assertIn({"field":"control_id","employee_id":self.old,"full_name":"交班场控"},crew["crew"])
        choices=self.client.get(self.swap,{"field":"control_id","previous_employee_id":self.old}).json()["results"]
        self.assertEqual([r["employee_id"] for r in choices],[self.new])
        data={"base_revision_no":crew["base_revision_no"],"previous_employee_id":self.old,"control_id":self.new,"change_reason":"运营补记临时顶班"}
        self.post(self.swap,{**data,"base_revision_no":9},400)
        self.post(self.swap,{**data,"host_id":self.old},400)
        self.post(self.swap,{**data,"control_id":self.old},400)
        self.post(self.swap,data)
        self.post(self.swap,data,400)
        pending=self.shift.changes.get(review_status_code="PENDING")
        self.assertEqual(self.shift.participants.get(role_code="CONTROL").employee_id,self.old)
        user=User.objects.get(username=self.accounts["MBOSS_E2E_SWAP_ENTRY"])
        with self.assertRaisesMessage(ValidationError,"另一名"):
            review_shift_change(change_id=pending.pk,approve=True,review_note="本人复核",actor_id=user.pk)
        # 只获准查看主播的审核员不能签审场控变更，也不会被展示签审入口。
        reader=create_operator(admin=self.admin,catalog=self.catalog,username="limited_shift_reviewer",password=PASSWORD,
            department=user.department,department_ids=(user.department_id,),menus=("pm.shift",),
            rights={"pm.shift":"view approve","pm.project":"view","pm.project_room":"view","pm.member":"view","hr.employee":"view"},
            read_fields={"pm.shift":{f.key for f in self.catalog.resources["pm.shift"].fields}-{"control_id"}})
        self.assertEqual(sign_in(self.client,reader.username,PASSWORD).status_code,200)
        listing=self.client.get("/api/pm/shifts/").json()["results"][0]
        self.assertNotIn("approve",listing.get("actions",[]))
        self.assertEqual(self.client.get(self.url+"approve/",{"pending_change_id":pending.pk}).status_code,403)
        self.post(self.url+"approve/",{"pending_change_id":pending.pk,"review_note":"未见人员"},403)
        self.login("REVIEW")
        self.assertEqual(self.client.get(self.swap).status_code,403)
        view=self.client.get(self.url+"approve/",{"pending_change_id":pending.pk}).json()
        self.assertIn(self.old,[p.get("control_id") for p in view["before"]["crew"]])
        self.assertIn(self.new,[p.get("control_id") for p in view["after"]["crew"]])
        self.post(self.url+"approve/",{"pending_change_id":pending.pk,"review_note":"已当面核对"})
        self.shift.refresh_from_db()
        self.assertEqual((self.shift.status_code,self.shift.current_revision_no),("DRAFT",2))
        self.assertEqual(self.shift.participants.get(role_code="CONTROL").employee_id,self.new)
        self.login("ENTRY")
        day=self.shift.business_date.isoformat()
        self.post(f"/api/pm/schedule-releases/{self.release.pk}/republish/",{
            "date_from":day,"date_to":day,"shift_revisions":[{"id":self.shift.pk,"revision_no":2}],"publish_note":"已复核换班"})
        snapshots=[r.items.get().published_snapshot for r in ScheduleRelease.objects.filter(release_code=self.release.release_code).order_by("revision_no")]
        self.assertEqual([[p["employee_id"] for p in s["participants"] if p["role_code"]=="CONTROL"] for s in snapshots],[[self.old],[self.new]])
        actual=LiveParticipant.objects.get(session__planned_shift=self.shift)
        self.assertEqual((actual.employee_id,actual.status_code),(self.old,"CONFIRMED"))

    def test_host_role_candidates_and_rejection_preserve_plan(self):
        host=self.shift.participants.get(role_code="HOST").employee_id
        self.assertEqual(self.client.get(self.swap,{"field":"host_id","previous_employee_id":self.old}).status_code,403)
        candidates=self.client.get(self.swap,{"field":"host_id","previous_employee_id":host}).json()["results"]
        new_host,=candidates
        data={"base_revision_no":1,"previous_employee_id":host,"host_id":new_host["employee_id"],"change_reason":"调整主播"}
        self.post(self.swap,{**data,"host_id":self.new},403)
        self.post(self.swap,data)
        pending=self.shift.changes.get(review_status_code="PENDING")
        self.login("REVIEW")
        self.post(self.url+"reject/",{"pending_change_id":pending.pk,"review_note":"继续沿用原主播"})
        self.shift.refresh_from_db()
        self.assertEqual((self.shift.current_revision_no,self.shift.status_code),(1,"PUBLISHED"))
        self.assertEqual(self.shift.participants.get(role_code="HOST").employee_id,host)
