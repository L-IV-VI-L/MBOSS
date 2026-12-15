"""建立独立的直播交接演练项目，账号和人员仅获本人的登记权限。"""

import secrets
from datetime import datetime, time, timedelta

from django.utils import timezone

from apps.core.models import User
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import (
    confirm_live_participant, confirm_live_session, record_live_participant, record_live_session,
    record_project_member,
)
from apps.pm.services.scheduling import create_shift, release_schedule
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations


def seed_live_duty(admin, catalog, *, day=None, prefix="handover", first_at=None, actual=True, include_tomorrow=False):
    """返回一次性账号、两个相邻班及其真实实播来源，可供隔离库或独立演练项目复用。"""
    day = day or timezone.localdate()
    start = first_at or datetime.combine(day, time(9), tzinfo=timezone.get_current_timezone())
    handoff, end = start + timedelta(minutes=90), start + timedelta(hours=3)
    first = min(day - timedelta(days=7), day.replace(day=1))
    department = Department.objects.create(code=prefix + "-ops", name=prefix + " 交接演练部")
    series = 100_000_000 + secrets.randbelow(1_000_000_000)
    keys = dict(code_month=day.replace(day=1), sequence_no=series, create_request_fingerprint="a" * 64)
    customer = Client.objects.create(**keys, client_code=prefix + "-c", create_request_key=prefix + "-c", name="交接演练客户")
    project = Project.objects.create(**keys, client=customer, project_code=prefix + "-p",
        create_request_key=prefix + "-p", name="直播交接演练项目", department=department, starts_on=first)
    ProjectVersion.objects.create(project=project, revision_no=1, effective_from_at=start - timedelta(days=7),
        project_status_code=Project.Status.ONGOING, department=department, department_name_snapshot=department.name,
        project_name_snapshot=project.name, recorded_at=timezone.now())
    room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code=prefix + "-r",
        name="交接演练一号直播间"), valid_from=first, status_code="CONFIRMED", confirmed_at=timezone.now())
    role = create_role(actor=admin, catalog=catalog, code=prefix + "_self", name="交接演练本人岗")
    grants = []
    for resource, actions in (("pm.self_gsv", ("view", "create")), ("pm.shift", ("view",))):
        for action in actions:
            fields = tuple(FieldRule(f"{resource}.field.{field.key}", "PLAIN" if action == "view" else "HIDDEN",
                                     can_write=action == "create") for field in catalog.resources[resource].fields
                           if field.needs_permission and (action == "view" or field.writable))
            grants.append(GrantRule(f"{resource}.action.{action}", "SELF", fields=fields))
    replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, grants=tuple(grants),
        menus=("pm.self_gsv.menu.manage", "pm.shift.menu.manage"))
    people, env = {}, {"MBOSS_DUTY_DAY": day.isoformat(), "MBOSS_DUTY_PREFIX": prefix}
    for key, label, position in (("host", "主播甲", "HOST"), ("first", "场控小李", "CONTROL"),
                                 ("next", "场控小王", "CONTROL"), ("sub", "替班小周", "CONTROL")):
        password = secrets.token_urlsafe(24) + "Aa1!"
        user = User.objects.create_user(prefix + "_" + key, password, department=department, must_change_password=False)
        assign_role(actor=admin, catalog=catalog, role_id=role.pk, user_id=user.pk)
        job = hire_employee(full_name=label, employee_no=prefix.upper() + "." + key.upper(), hired_on=first,
                            assignment=AssignmentDetails(department.pk, "主播" if position == "HOST" else "场控", "REGULAR"))
        job.employee.account = user
        job.employee.save(update_fields=["account"])
        people[key] = record_project_member(project_id=project.pk, project_room_id=room.pk,
            employee_id=job.employee_id, role_code=position, valid_from=first)
        env["MBOSS_DUTY_" + key.upper() + "_PASSWORD"] = password
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username=prefix + "_review", password=password,
        department=department, department_ids=(department.pk,), menus=("pm.self_gsv",),
        rights={"pm.self_gsv": "view review", "pm.participant": "view"})
    env["MBOSS_DUTY_REVIEW_PASSWORD"] = password
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username=prefix + "_manager", password=password,
        department=department, department_ids=(department.pk,), menus=("pm.self_gsv",),
        rights={"pm.self_gsv": "view confirm_duty_gsv", "pm.participant": "view"})
    env["MBOSS_DUTY_MANAGER_PASSWORD"] = password
    shifts = []
    for code, control, begin, finish in (("A", "first", start, handoff), ("B", "next", handoff, end)):
        shifts.append(create_shift(project_room_id=room.pk, shift_key=prefix + "-" + code, shift_code=code,
            business_date=begin.date(), planned_start_at=begin, planned_end_at=finish,
            participants=[{"employee_id": m.employee_id, "role_code": m.role_code} for m in (people["host"], people[control])]))
    release_schedule(project_id=project.pk, release_code=prefix + "-release", date_from=day, date_to=end.date(),
                     shift_revisions={s.pk: s.current_revision_no for s in shifts}, base_revision_no=0, actor_id=admin.pk)
    env.update(MBOSS_DUTY_A=str(shifts[0].pk), MBOSS_DUTY_B=str(shifts[1].pk))
    if include_tomorrow:
        # 浏览器核验明日班次可预览，且不挤占当天的上播和场控办理入口。
        tomorrow = day + timedelta(days=1)
        future = create_shift(project_room_id=room.pk, shift_key=prefix + "-tomorrow", shift_code="C",
            business_date=tomorrow, planned_start_at=start + timedelta(days=1), planned_end_at=handoff + timedelta(days=1),
            participants=[{"employee_id": people["host"].employee_id, "role_code": "HOST"}])
        release_schedule(project_id=project.pk, release_code=prefix + "-next", date_from=tomorrow, date_to=tomorrow,
                         shift_revisions={future.pk: future.current_revision_no}, base_revision_no=0, actor_id=admin.pk)
        env["MBOSS_DUTY_TOMORROW"] = tomorrow.isoformat()
    actuals = {}
    if actual:
        session = confirm_live_session(record_live_session(project_room_id=room.pk, business_date=day,
            actual_start_at=start, actual_end_at=end, session_key=prefix + "-live", planned_shift_id=shifts[0].pk).pk)
        for key, begin, finish in (("host", start, end), ("first", start, handoff), ("next", handoff, end)):
            member = people[key]
            actuals[key] = confirm_live_participant(record_live_participant(session_id=session.pk,
                employee_id=member.employee_id, role_code=member.role_code, member_id=member.pk,
                joined_at=begin, left_at=finish).pk)
    return env, people, shifts, actuals
