"""同直播间三个不同排班，覆盖本人、同事、子部门和旁支部门。"""

import secrets
from datetime import timedelta

from django.utils import timezone
from apps.core.models import User
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import LiveRoom, LiveSession, Project, ProjectRoom, ProjectVersion, Shift, ShiftParticipant
from apps.pm.services.metrics import confirm_session_metric, confirm_performance_attribution
from apps.pm.services.operations import (
    record_live_session,
    confirm_live_session,
    record_project_member,
    record_live_participant,
    confirm_live_participant,
)
from apps.pm.services.violations import confirm_violation, record_violation
from apps.pm.services.workbench_live import register_interval, register_attribution
from apps.rbac.services.authorization import (
    FieldRule,
    GrantRule,
    assign_role,
    create_role,
    replace_authorizations,
)


def scope_account(admin, catalog, name, dept, scope, resources, employee=None, hidden=()):
    """使用真实的查看授权，排班和 HR 职位本身不授予菜单或动作。"""
    password = secrets.token_urlsafe(24) + "Aa1!"
    actor = User.objects.create_user("scope_" + name, password, department=dept, must_change_password=False)
    if employee:
        Employee.objects.filter(pk=employee).update(account=actor)
    role = create_role(
        actor=admin, catalog=catalog, code="scope_" + name, name="经营联验 " + name, protected=True
    )
    grants = []
    for code in resources:
        fields = tuple(
            FieldRule(f"{code}.field.{f.key}", "PLAIN")
            for f in catalog.resources[code].fields
            if f.needs_permission and f.key not in hidden
        )
        grants.append(GrantRule(code + ".action.view", scope, fields=fields))
    replace_authorizations(
        actor=admin,
        catalog=catalog,
        role_id=role.pk,
        grants=tuple(grants),
        menus=tuple(c + ".menu.manage" for c in resources),
    )
    assign_role(actor=admin, catalog=catalog, user_id=actor.pk, role_id=role.pk)
    return password


def seed_operating_scope(seed, admin, catalog):
    child = seed.room.project.department
    parent = Department.objects.create(code="SCOPE-PARENT", name="经营范围父部门")
    sibling = Department.objects.create(code="SCOPE-SIBLING", name="经营范围旁支部门")
    child.parent = parent
    child.save(update_fields=["parent"])

    def hire(code, name):
        return hire_employee(
            full_name=name,
            employee_no="SCOPE-" + code,
            hired_on=seed.room.project.starts_on,
            assignment=AssignmentDetails(child.pk, name, Assignment.EmploymentType.REGULAR),
        ).employee_id

    control = hire("control", "排班场控甲")
    other = hire("other", "排班场控乙")
    host2 = hire("host2", "经营样例主播乙")
    controls = ("pm.shift", "pm.live_session", "pm.live_interval", "pm.violation")
    personals = ("pm.participant", "pm.attribution", "pm.host_report")
    roster = ("pm.project", "pm.project_room", "pm.member", "hr.employee")
    passwords = {}
    for name, dept, scope, resources, employee in (
        ("control", child, "SELF", controls, control),
        ("host", child, "SELF", personals, seed.host.employee_id),
        ("manager", parent, "DEPT_AND_CHILD", controls + personals + roster, None),
    ):
        passwords["MBOSS_E2E_SCOPE_" + name.upper()] = scope_account(
            admin, catalog, name, dept, scope, resources, employee
        )
    # 场次来源登记及口径维护分别赋权，浏览器使用普通业务账号办理。
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="funnel_editor", password=password, department=child,
                    department_ids=(child.pk,), menus=("pm.live_session",),
                    rights={"pm.live_session":"view register_funnel confirm_funnel", "pm.funnel_definition":"view create"})
    passwords["MBOSS_E2E_FUNNEL_EDITOR"] = password
    room = seed.room
    passwords["MBOSS_E2E_SCOPE_PROJECT_NAME"] = room.project.name
    for person in (control, other):
        record_project_member(project_id=room.project_id, project_room_id=room.pk, employee_id=person,
                              role_code="CONTROL", valid_from=room.valid_from)
    version = room.project.versions.first()
    slots = []
    for i, (person, code) in enumerate(((control, "A"), (control, "B"), (other, "C"))):
        start = seed.start + timedelta(days=i)
        shift = Shift.objects.create(
            project_room=room,
            project_version=version,
            shift_key="SCOPE-" + code,
            shift_code=code,
            business_date=timezone.localdate(start),
            planned_start_at=start,
            planned_end_at=start + timedelta(hours=1),
            last_changed_at=start,
            status_code=Shift.Status.PUBLISHED,
        )
        ShiftParticipant.objects.create(shift=shift, employee_id=person, role_code="CONTROL")
        slots.append(shift)
        passwords["MBOSS_E2E_SCOPE_SHIFT_" + code] = str(shift.pk)
    LiveSession.objects.filter(pk=seed.session.pk).update(planned_shift=slots[0])
    for slot, gmv in ((slots[1], "820"), (slots[2], "905")):
        start, end = slot.planned_start_at, slot.planned_end_at
        live = confirm_live_session(
            record_live_session(
                project_room_id=room.pk,
                planned_shift_id=slot.pk,
                business_date=slot.business_date,
                actual_start_at=start,
                actual_end_at=end,
                session_key="scope-" + slot.shift_key,
            ).pk
        )
        metric = confirm_session_metric(
            register_interval(
                live,
                start,
                end,
                {"gmv": gmv, "ad_spend": "12", "source_reference": slot.shift_key},
                "scope-read-" + slot.shift_key,
                admin.pk,
            ).pk
        )
        if slot == slots[2]:
            member = record_project_member(
                project_id=room.project_id,
                project_room_id=room.pk,
                employee_id=host2,
                role_code="HOST",
                valid_from=room.project.starts_on,
            )
            participant = confirm_live_participant(
                record_live_participant(
                    session_id=live.pk,
                    member_id=member.pk,
                    employee_id=host2,
                    role_code="HOST",
                    joined_at=start,
                    left_at=end,
                    performance_share="1",
                ).pk
            )
            confirm_performance_attribution(
                register_attribution(
                    participant,
                    metric,
                    {"personal_gsv": "705", "personal_ad_spend": "10", "source_reference": "本人归因乙"},
                    "scope-second-host",
                    admin.pk,
                ).pk
            )
    month = room.project.starts_on.replace(day=1)

    def extra(dept, code, index):
        project = Project.objects.create(
            project_code=code,
            name=dept.name + "项目",
            department=dept,
            client=room.project.client,
            starts_on=month,
            code_month=month,
            sequence_no=index,
            create_request_key=code,
            create_request_fingerprint="e" * 64,
        )
        ProjectVersion.objects.create(
            project=project,
            revision_no=1,
            department=dept,
            department_name_snapshot=dept.name,
            project_name_snapshot=project.name,
            project_status_code=project.status_code,
            effective_from_at=seed.start - timedelta(days=1),
            recorded_at=timezone.now(),
        )
        link = ProjectRoom.objects.create(
            project=project,
            room=LiveRoom.objects.create(room_code=code, name=code),
            valid_from=month,
            status_code="CONFIRMED",
            confirmed_at=timezone.now(),
        )
        # 无排班的已确认场次仍向所属部门授权，不能通过同房间或同一人推断场控关联。
        return confirm_live_session(
            record_live_session(
                project_room_id=link.pk,
                session_key=code,
                business_date=seed.start.date(),
                actual_start_at=seed.start,
                actual_end_at=seed.end,
            ).pk
        )

    passwords["MBOSS_E2E_SCOPE_ROOT_SESSION"] = str(extra(parent, "SCOPE-ROOT", 94401).pk)
    passwords["MBOSS_E2E_SCOPE_OUTSIDE_SESSION"] = str(extra(sibling, "SCOPE-OTHER", 94402).pk)
    for code, slot in zip(("A", "B", "C"), slots):
        session = LiveSession.objects.get(planned_shift=slot)
        passwords["MBOSS_E2E_SCOPE_SESSION_" + code] = str(session.pk)
        if code in ("A", "C"):
            fact = confirm_violation(record_violation(
                project_id=room.project_id, session_id=session.pk, occurred_at=session.actual_start_at,
                level_code=2 if code == "A" else 5, occurrence_count=3 if code == "A" else None,
                assessment_point="商品说明", description="核对直播告知",
                action_code="WARNING" if code == "A" else "STOP_STREAM",
                stop_duration_minutes=None if code == "A" else 1440, source_reference="班次原始凭据-" + code,
                source_record_key="SCOPE-ISSUE-" + code, source_version_key="1",
            ).pk)
            passwords["MBOSS_E2E_SCOPE_ISSUE_" + code] = str(fact.pk)
    return passwords
