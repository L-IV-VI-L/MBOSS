"""隔离库和 5174 专用测试项目共用的两班样例。两次实播由同一员工在不同项目完成。"""
import secrets
from datetime import datetime, time, timedelta
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import (confirm_live_participant, confirm_live_session, record_live_participant,
                                         record_live_session, record_project_member)
from apps.pm.services.scheduling import create_shift, release_schedule


def grading_projects():
    first = timezone.localdate() - timedelta(days=60)
    month = first.replace(day=1)
    client = Client.objects.create(client_code="VIO-QA", name="分级验收客户", code_month=month, sequence_no=9780,
        create_request_key="VIO-QA", create_request_fingerprint="1"*64)
    projects = []
    for index, suffix in enumerate(("A", "B")):
        code = "VIO-QA-" + suffix
        dept = Department.objects.create(code=code, name="分级验收部门" + suffix)
        project = Project.objects.create(client=client, department=dept, project_code=code, name="班次违规验收项目" + suffix,
            starts_on=first, code_month=month, sequence_no=9780+index, create_request_key=code, create_request_fingerprint="2"*64)
        ProjectVersion.objects.create(project=project, department=dept, revision_no=1, department_name_snapshot=dept.name,
            project_name_snapshot=project.name, project_status_code=project.status_code, recorded_at=timezone.now(),
            effective_from_at=datetime.combine(first, time.min, tzinfo=timezone.get_default_timezone()))
        projects.append(project)
    return projects


def grading_sessions(projects, prefix):
    day = timezone.localdate() - timedelta(days=2)
    person = hire_employee(full_name="联验主播" + prefix[-4:], employee_no=prefix,
        hired_on=day-timedelta(days=1), assignment=AssignmentDetails(projects[0].department_id, "主播", "REGULAR")).employee
    participants = []
    for index, project in enumerate(projects):
        code = prefix + "-" + str(index)
        business_day = day + timedelta(days=index)
        # 第一班跨午夜，归档依然使用开班业务日。
        start = datetime.combine(business_day, time(23, 30) if index == 0 else time(10), tzinfo=timezone.get_default_timezone())
        end = start + timedelta(hours=1)
        room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code=code, name="违规验收间" + code),
            valid_from=day, status_code="CONFIRMED", confirmed_at=timezone.now())
        member = record_project_member(project_id=project.pk, project_room_id=room.pk, employee_id=person.pk,
                                       role_code="HOST", valid_from=day)
        shift = create_shift(project_room_id=room.pk, shift_key=code, business_date=business_day, shift_code="A",
            planned_start_at=start, planned_end_at=end, participants=[{"employee_id":person.pk,"role_code":"HOST","display_order":0}])
        release_schedule(project_id=project.pk, release_code=code, date_from=business_day, date_to=business_day,
                         shift_revisions={shift.pk:1}, publish_note="违规验收班次")
        session = record_live_session(project_room_id=room.pk, session_key=code, planned_shift_id=shift.pk,
                                      actual_start_at=start, actual_end_at=end, business_date=business_day)
        confirm_live_session(session.pk)
        row = record_live_participant(session_id=session.pk, member_id=member.pk, employee_id=person.pk, role_code="HOST",
                                      joined_at=start, left_at=end, performance_share="1")
        participants.append(confirm_live_participant(row.pk))
    return participants


def grading_roles(admin, catalog, projects, prefix, *, configure):
    """正式开发库中规则账号只读，改全公司的配置在隔离库验收。"""
    env = {}
    common = {"pm.participant":"view", "pm.live_session":"view", "pm.shift":"view", "pm.project":"view", "hr.employee":"view"}
    for role, actions in (("entry", "view create revise review"), ("review", "view review")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        rights = {**common, "pm.violation": "view", "pm.violation_entry": actions.removeprefix("view "),
                  "pm.violation_rule": "view create" if configure and role=="review" else "view"}
        user = create_operator(admin=admin, catalog=catalog, username=prefix+"_"+role, password=password,
            department=projects[0].department, department_ids=tuple(dict.fromkeys(p.department_id for p in projects)),
            menus=("pm.violation",), rights=rights)
        env["MBOSS_E2E_VIO_"+role.upper()] = user.username
        env["MBOSS_E2E_VIO_"+role.upper()+"_PASSWORD"] = password
    return env


def browser_fields(rows, *, configure):
    env = {"MBOSS_E2E_VIO_CONFIG": "1" if configure else "0"}
    for letter, row in zip(("A", "B"), rows):
        env["MBOSS_E2E_VIO_"+letter] = str(row.pk)
        env["MBOSS_E2E_VIO_"+letter+"_DAY"] = row.session.business_date.isoformat()
    return env


def seed_grading(admin, catalog):
    projects = grading_projects()
    return {**grading_roles(admin, catalog, projects, "viograde", configure=True),
            **browser_fields(grading_sessions(projects, "EDGE-VIO"), configure=True)}
