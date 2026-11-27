"""项目业绩实操样本，以真实确认的参播段与归因构造 1、1、3 的主播名次。"""
from datetime import timedelta
import secrets

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Position
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.pm.services.metrics import (confirm_metric_capture,confirm_performance_attribution,confirm_session_metric,
                                     record_metric_capture,record_performance_attribution,record_session_metric)
from apps.pm.services.operations import (record_project_member,record_live_session,confirm_live_session,
                                        record_live_participant,confirm_live_participant)


def seed_achievement_report(seed, admin, catalog):
    """复用已有测试主播的 18,000 GSV，另建两名主播及经理的计薪天数。"""
    month, room = seed.start.date().replace(day=1), seed.room
    department = room.project.department
    position = Position.objects.create(department=department,code="ACH-HOST",name="专场主播")
    for offset, name, gsv in ((1,"并列主播","18000"),(2,"专场主播样例","6000")):
        job = hire_employee(full_name=name,hired_on=month,employee_no=f"ACH-{offset}" if offset==1 else None,
            assignment=AssignmentDetails(department.pk, employment_type_code="REGULAR",
                position_name="驻场主播（旧岗）" if offset==1 else None, position_id=position.pk if offset==2 else None))
        member = record_project_member(project_id=room.project_id,project_room_id=room.pk,employee_id=job.employee_id,
                                       role_code="HOST",valid_from=month)
        start = seed.start+timedelta(days=offset)
        end = start+timedelta(minutes=90)
        live = confirm_live_session(record_live_session(project_room_id=room.pk,session_key=f"ach-live-{offset}",
            business_date=start.date(),actual_start_at=start,actual_end_at=end).pk)
        participant = confirm_live_participant(record_live_participant(session_id=live.pk,member_id=member.pk,
            employee_id=job.employee_id,role_code="HOST",joined_at=start,left_at=end,performance_share="1").pk)
        common = dict(project_id=room.project_id,session_id=live.pk,captured_at=end,
                      coverage_start_at=start,coverage_end_at=end,source_version_key="1",reading_kind_code="INTERVAL")
        reading = confirm_metric_capture(record_metric_capture(**common,scope_code="SESSION",
            source_record_key=f"ach-room-{offset}",gmv="20000",ad_spend="3000").pk)
        metric = confirm_session_metric(record_session_metric(session_id=live.pk,interval_start_at=start,
                                        interval_end_at=end,end_capture_id=reading.pk).pk)
        person = confirm_metric_capture(record_metric_capture(**common,scope_code="PARTICIPANT",
            live_participant_id=participant.pk,source_record_key=f"ach-person-{offset}",gsv=gsv).pk)
        confirm_performance_attribution(record_performance_attribution(live_participant_id=participant.pk,
            session_metric_id=metric.pk,gsv_source_capture_id=person.pk,attribution_method_code="HOST_SHARE",
            attributed_ad_spend="3000",attribution_note="联验归因").pk)
    confirm_attendance_month(record_attendance_month(employee_id=seed.manager.employee_id,employment_id=seed.manager.pk,
        period_month=month,unit_code="DAY",required_units="20",credited_units="18",
        source=AttendanceSource("MANUAL","ach-manager","1")).pk)
    password=secrets.token_urlsafe(24)+"Aa1!"
    create_operator(admin=admin,catalog=catalog,username="browser_achievements",password=password,
        department=department,department_ids=(department.pk,),menus=("hr.achievement",),
        rights={key:"view" for key in ("hr.achievement","hr.employee","hr.position","hr.attendance_month","pm.project",
            "pm.member","pm.project_room","pm.live_session","pm.participant","pm.live_interval","pm.attribution")})
    return {"MBOSS_E2E_ACHIEVEMENT_PASSWORD":password,"MBOSS_E2E_ACHIEVEMENT_PROJECT":str(room.project_id),
            "MBOSS_E2E_ACHIEVEMENT_POSITION":str(position.pk)}
