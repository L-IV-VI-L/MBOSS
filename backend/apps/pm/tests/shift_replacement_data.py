"""准备独立换班样例，实播记录保留原场控；浏览器账号分别负责申请、审核和重发。"""
import secrets
from datetime import datetime,time,timedelta
from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails,hire_employee
from apps.org.models import Department
from apps.pm.models import Client,LiveRoom,Project,ProjectRoom,ProjectVersion
from apps.pm.services.operations import (confirm_live_participant,confirm_live_session,record_live_participant,
                                         record_live_session,record_project_member)
from apps.pm.services.scheduling import create_shift,release_schedule


def create_example(project, prefix):
    day=timezone.localdate()-timedelta(days=1)
    first=day-timedelta(days=3)
    start=datetime.combine(day,time(9),tzinfo=timezone.get_default_timezone())
    end=start+timedelta(hours=2)
    room=ProjectRoom.objects.create(project=project,room=LiveRoom.objects.create(room_code=prefix,name="换班验收直播间 "+prefix),
        valid_from=first,status_code="CONFIRMED",confirmed_at=timezone.now())
    people=[]
    for suffix,name,role in (("H","换班主播","HOST"),("B","备案替补主播","HOST"),("C","交班场控","CONTROL"),("N","接班场控","CONTROL")):
        person=hire_employee(full_name=name,employee_no=prefix+"-"+suffix,hired_on=first,
            assignment=AssignmentDetails(project.department_id, "主播" if role=="HOST" else "场控","REGULAR")).employee
        record_project_member(project_id=project.pk,project_room_id=room.pk,employee_id=person.pk,role_code=role,valid_from=first)
        people.append(person)
    host,other,old,new=people
    shift=create_shift(project_room_id=room.pk,shift_key=prefix,business_date=day,shift_code="B",
        planned_start_at=start,planned_end_at=end,participants=[
            {"employee_id":host.pk,"role_code":"HOST","display_order":0},{"employee_id":old.pk,"role_code":"CONTROL","display_order":1}])
    release=release_schedule(project_id=project.pk,release_code=prefix,date_from=day,date_to=day,shift_revisions={shift.pk:1},
                             publish_note="换班验收初版 "+prefix)
    session=record_live_session(project_room_id=room.pk,session_key=prefix,planned_shift_id=shift.pk,
                                actual_start_at=start,actual_end_at=end,business_date=day)
    confirm_live_session(session.pk)
    actual=record_live_participant(session_id=session.pk,employee_id=old.pk,role_code="CONTROL",joined_at=start,left_at=end,
                                   member_id=shift.participants.get(role_code="CONTROL").member_id)
    confirm_live_participant(actual.pk)
    return shift,release,actual,old,new,host,other


def create_review_roles(admin,catalog,department,*,prefix):
    result={}
    for label,actions in (("entry","view replace_person"),("review","view approve reject")):
        rights={"pm.shift":actions,"pm.project":"view","pm.project_room":"view","pm.member":"view","hr.employee":"view","pm.room":"view"}
        menus=["pm.shift"]
        if label=="entry":
            rights["pm.schedule_release"]="view republish"
            menus.append("pm.schedule_release")
        password=secrets.token_urlsafe(24)+"Aa1!"
        user=create_operator(admin=admin,catalog=catalog,username=prefix+"_"+label,password=password,
            department=department,department_ids=(department.pk,),menus=menus,rights=rights)
        result["MBOSS_E2E_SWAP_"+label.upper()]=user.username
        result["MBOSS_E2E_SWAP_"+label.upper()+"_PASSWORD"]=password
    return result


def seed_replacement(admin,catalog):
    day=timezone.localdate()-timedelta(days=1)
    starts=day-timedelta(days=7)
    month=starts.replace(day=1)
    dept=Department.objects.create(code="SHIFT-SWAP",name="换班验收部")
    client=Client.objects.create(client_code="SHIFT-SWAP",name="换班验收客户",code_month=month,sequence_no=9368,
        create_request_key="SHIFT-SWAP",create_request_fingerprint="8"*64)
    project=Project.objects.create(client=client,department=dept,project_code="SHIFT-SWAP",name="班次换人验收项目",starts_on=starts,
        code_month=month,sequence_no=9368,create_request_key="SHIFT-SWAP",create_request_fingerprint="8"*64)
    ProjectVersion.objects.create(project=project,department=dept,revision_no=1,department_name_snapshot=dept.name,
        project_name_snapshot=project.name,project_status_code=project.status_code,recorded_at=timezone.now(),
        effective_from_at=datetime.combine(starts,time.min,tzinfo=timezone.get_default_timezone()))
    shift,release,*_=create_example(project,"TEST-SHIFT-SWAP")
    return {**create_review_roles(admin,catalog,dept,prefix="shift_swap"),"MBOSS_E2E_SWAP_SHIFT":str(shift.pk),
            "MBOSS_E2E_SWAP_RELEASE":release.release_code}
