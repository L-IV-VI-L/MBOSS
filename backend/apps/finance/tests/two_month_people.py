"""两月样本的 HR、项目建档、实播和工资。工资与人工成本均从同一位员工的原单生成。"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from apps.core.tests.test_authentication import submit
from apps.hr.models import Assignment
from apps.hr.services import employee_costs, payroll, payroll_inputs, payroll_processing
from apps.hr.services.attendance import (
    AttendanceSource,
    confirm_attendance_month,
    record_attendance_month,
)
from apps.hr.services.employment import (
    AssignmentDetails,
    hire_employee,
    leave_employment,
)
from apps.hr.tests.attendance_file_samples import workbook
from apps.pm.models import LiveRoom
from apps.pm.services import multirole_shares, operations, projects, scheduling


ZONE = ZoneInfo("Asia/Shanghai")


def clock(day, hour=12):
    """按上海业务日期回放已结束的样本期，只改变本次验收进程的时间。"""
    return patch(
        "django.utils.timezone.now",
        return_value=datetime.combine(day, time(hour), tzinfo=ZONE),
    )


def roster(dept, month, end, code, hr, manager):
    """建一名员工、两项目两直播间，主播负责两项目，内容岗只在乙。"""
    job = hire_employee(
        full_name="验收员工" + code,
        employee_no=code,
        hired_on=month,
        assignment=AssignmentDetails(
            dept.pk, "主播", Assignment.EmploymentType.REGULAR
        ),
        actor_id=hr.pk,
    )
    standard = payroll_inputs.record_wage_standard(
        employee_id=job.employee_id,
        employment_id=job.pk,
        valid_from=month,
        valid_to=end + timedelta(days=1),
        actor_id=hr.pk,
        source_system_code="MANUAL",
        source_record_key=code + "-WAGE",
        source_version_key="1",
        items=[
            {
                "item_code": "BASIC",
                "item_name_snapshot": "基本工资",
                "amount": "1000",
                "attendance_policy_code": "PRORATE",
            }
        ],
    )
    payroll_inputs.confirm_wage_standard(standard.pk, actor_id=hr.pk)
    buyer = projects.create_client(
        request_key=code + "-client", name="验收品牌方" + code, actor_id=manager.pk
    )
    brands = []
    for i, name in enumerate(("甲项目", "乙项目")):
        # 房间是独立主档，各项目的关系、成员、首版和目标由正式建档服务生成。
        room = LiveRoom.objects.create(
            room_code=f"{code}-R{i}", name=name + "直播间 " + code
        )
        opening = projects.ProjectOpening(
            client_id=buyer.pk,
            department_id=dept.pk,
            name=f"{name} {code}",
            starts_on=month,
            ends_on=end,
            room_ids=(room.pk,),
            leader_id=None,
            host_ids=(job.employee_id,),
            target_month=month,
            target_gsv="10000",
            target_settlement="2000" if i == 0 else "1000",
            target_roi="2",
            base_service_fee="0",
            commission_amount="0",
        )
        project = projects.create_project(
            request_key=f"{code}-P{i}", opening=opening, actor_id=manager.pk
        )
        membership = dict(
            project_id=project.pk,
            project_room_id=project.room_links.get().pk,
            employee_id=job.employee_id,
            valid_from=month,
            valid_to=end + timedelta(days=1),
            actor_id=manager.pk,
        )
        operations.record_project_member(role_code="HOST", **membership)
        if i == 1:
            operations.record_project_member(role_code="CONTENT", **membership)
        brands.append(project)
    return job, tuple(brands)


def finish_employment(job, last_day, actor):
    """次月最后一天仍计薪，第三个月起这段任用退出工资候选，既有工资关联仍在。"""
    ended = leave_employment(
        employment_id=job.pk,
        left_on=last_day,
        leave_reason="两月验收期满",
        actor_id=actor.pk,
    )
    following = last_day + timedelta(days=1)
    assignment = Assignment.objects.get(employment=ended)
    assert ended.left_on == last_day and assignment.valid_to == following
    assert (
        payroll_processing.payroll_assignments(last_day.replace(day=1))
        .filter(pk=assignment.pk)
        .exists()
    )
    assert (
        not payroll_processing.payroll_assignments(following)
        .filter(pk=assignment.pk)
        .exists()
    )
    return ended


def live_shifts(projects_in_scope, job, period, manager, code):
    """每月甲实播两小时、乙一小时。保留计划、确认场次和确认参与段三张原单。"""
    for i, project in enumerate(projects_in_scope):
        room = project.room_links.get()
        day = period.replace(day=5 + i)
        start = datetime.combine(day, time(9), tzinfo=ZONE)
        end = start + timedelta(hours=2 - i)
        member = project.members.get(
            project_room=room, employee=job.employee, role_code="HOST"
        )
        person = {
            "employee_id": job.employee_id,
            "member_id": member.pk,
            "role_code": "HOST",
            "performance_share": "1",
        }
        key = f"{code}-{day:%Y%m%d}"
        with clock(day):
            shift = scheduling.create_shift(
                project_room_id=room.pk,
                shift_key=key,
                shift_code="A",
                business_date=day,
                participants=[person],
                planned_start_at=start,
                planned_end_at=end,
                actor_id=manager.pk,
            )
            live = operations.record_live_session(
                project_room_id=room.pk,
                session_key=key,
                actual_start_at=start,
                actual_end_at=end,
                business_date=day,
                planned_shift_id=shift.pk,
                actor_id=manager.pk,
            )
            operations.confirm_live_session(live.pk, actor_id=manager.pk)
            participant = operations.record_live_participant(
                session_id=live.pk,
                joined_at=start,
                left_at=end,
                **person,
                actor_id=manager.pk,
            )
            operations.confirm_live_participant(participant.pk, actor_id=manager.pk)


def attendance_workbook(period, employee_no, name, credited):
    """返回工作台上传所用的同一份 XLSX（Base64），写入附件时将返回值解码为二进制。"""
    return workbook(
        [
            ["月份", "姓名", "工号", "应出勤天数", "实际出勤天数"],
            [period.strftime("%Y-%m"), name, employee_no, 20, credited],
        ]
    )


def wages(job, hr, session, period, credited, code):
    """HR 上传 XLSX 预览后确认计薪天数，验证应发、实发、公司应承担的月成本。"""
    key = f"{code}-{period:%Y%m}"
    book = attendance_workbook(
        period, job.employee_no, job.employee.full_name, credited
    )
    preview = submit(
        session, "/api/hr/attendance-months/file-preview/", {"workbook_data": book}
    )
    assert preview.status_code == 200, preview.content
    parsed = preview.json()
    assert parsed.get("period") == period.strftime("%Y-%m"), parsed
    (row,) = parsed["rows"]
    assert (row["number"], row["name"], row["identity_issue"]) == (
        job.employee_no,
        job.employee.full_name,
        "",
    )
    # 和 HR 页面相同，解析文件不会写工资，必须采用解析值并单独确认月出勤。
    days = row["metrics"]
    attendance = record_attendance_month(
        employee_id=job.employee_id,
        employment_id=job.pk,
        period_month=period,
        unit_code="DAY",
        required_units=days["应出勤天数"],
        credited_units=days["实际出勤天数"],
        source=AttendanceSource("MANUAL", key + "-ATT", "1"),
        actor_id=hr.pk,
    )
    confirm_attendance_month(attendance.pk, actor_id=hr.pk)
    social = payroll_inputs.confirm_social_input(
        payroll_inputs.record_social_input(
            employee_id=job.employee_id,
            period_month=period,
            source_system_code="FINANCE",
            source_record_key=key + "-SOC",
            source_version_key="1",
            personal_amount="100",
            employer_amount="200",
            actor_id=hr.pk,
        ).pk,
        actor_id=hr.pk,
    )
    trial = payroll_processing.trial_for_assignment(
        Assignment.objects.get(employment=job), period, {}, hr.pk
    )
    gross = payroll.confirm_payroll_gross(trial.pk, actor_id=hr.pk)
    tax = payroll_processing.enter_tax(
        gross, {"tax_amount": "20", "source_record_key": key + "-TAX"}, hr.pk
    )
    net = payroll.confirm_payroll_net(
        gross.pk, social_input_id=social.pk, tax_input_id=tax.pk, actor_id=hr.pk
    )
    amounts = payroll.payroll_amounts(net)
    assert net.attendance_month_id == attendance.pk
    assert Decimal(amounts["gross_amount"]) == credited * 50
    assert Decimal(amounts["net_amount"]) == credited * 50 - 120
    cost = employee_costs.confirm_employee_month_cost(
        employee_costs.prepare_employee_month_cost(
            employee_id=job.employee_id,
            period_month=period,
            payroll_record_ids=[net.pk],
            social_input_id=social.pk,
            actor_id=hr.pk,
        ).pk,
        actor_id=hr.pk,
    )
    assert employee_costs.get_employee_month_cost_amount(cost) == credited * 50 + 200
    return cost


def labor(cost, manager, host, content, expected, prior=None):
    """核对真实任期和实播权重，再保存当前人月的初版或更正版分摊。"""
    roles, _, digest = multirole_shares.structure(cost, [])
    _, direct, common = multirole_shares.available(cost)
    calc = multirole_shares.calculate(
        cost,
        roles,
        direct,
        common,
        {
            "HOST": {"amount": str(host)},
            "CONTENT": {"amount": str(content)},
        },
    )
    assert [Decimal(p["amount"]) for p in calc["projects"]] == list(expected), calc
    reason = (
        "次月复核，调整上月两岗承担额" if prior else "按实播与内容职责核定两岗普通人工"
    )
    saved = multirole_shares.save(
        cost, calc, digest, [], prior.pk if prior else None, reason, manager.pk
    )
    assert saved.revision_no == (2 if prior else 1)
    return saved
