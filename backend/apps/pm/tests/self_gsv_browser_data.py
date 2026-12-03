"""浏览器联验使用同部门账号和真实实播参与关系验证本人范围及独立复核。"""
import secrets
from datetime import timedelta

from apps.core.models import User
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.pm.services.operations import confirm_live_participant, record_live_participant, record_project_member
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations


def seed_self_gsv(seed, admin, catalog):
    department = seed.projects[0].department
    spec = catalog.resources["pm.self_gsv"]
    role = create_role(actor=admin, catalog=catalog, code="browser_gsv_self", name="联验个人 GSV", protected=True)
    read_fields = tuple(FieldRule("pm.self_gsv.field." + field.key, "PLAIN")
                        for field in spec.fields if field.needs_permission)
    write_fields = tuple(FieldRule("pm.self_gsv.field." + field.key, can_write=True)
                         for field in spec.fields if field.writable and field.needs_permission)
    replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=("pm.self_gsv.menu.manage",),
                           grants=(GrantRule("pm.self_gsv.action.view", "SELF", fields=read_fields),
                                   GrantRule("pm.self_gsv.action.create", "SELF", fields=write_fields)))
    credentials = {}
    for code, job in (("host", seed.host), ("control", seed.manager)):
        password = secrets.token_urlsafe(24) + "Aa1!"
        actor = User.objects.create_user("browser_gsv_" + code, password, department=department, must_change_password=False)
        assign_role(actor=admin, catalog=catalog, role_id=role.pk, user_id=actor.pk)
        job.employee.account = actor
        job.employee.save(update_fields=["account"])
        credentials["MBOSS_E2E_GSV_" + code.upper() + "_PASSWORD"] = password
    # 主播跨两个已有经营区间；场控只参与前半小时，两人登记同场各自的差额。
    control = record_project_member(project_id=seed.room.project_id, project_room_id=seed.room.pk,
                                    employee_id=seed.manager.employee_id, role_code="CONTROL", valid_from=seed.start.date())
    confirm_live_participant(record_live_participant(session_id=seed.session.pk, employee_id=seed.manager.employee_id,
                             member_id=control.pk, role_code="CONTROL", joined_at=seed.start,
                             left_at=seed.start + timedelta(minutes=30)).pk)
    password = secrets.token_urlsafe(24) + "Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_gsv_review", password=password,
                    department=department, department_ids=(department.pk,), menus=("pm.self_gsv",),
                    rights={"pm.self_gsv": "view review", "pm.attribution": "view create revise confirm"})
    credentials["MBOSS_E2E_GSV_REVIEW_PASSWORD"] = password
    return credentials
