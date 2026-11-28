"""工资核算工作台及浏览器回归共用的合成源数据。"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone
from apps.hr.models import Assignment
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, transfer_assignment
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department
from apps.pm.models import Client as BrandClient, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member


MONTH = date(2026, 11, 1)
ZONE = ZoneInfo("Asia/Shanghai")



def create_employee(key, dept, *, with_attendance=True, social_details=None, wage_items=None, hired_on=MONTH):
    """准备计薪主档；从工作台办理出勤的用例只预置工资标准和社保。"""
    job = hire_employee(full_name=f"合成{key}", employee_no=key, hired_on=hired_on,
                        assignment=AssignmentDetails(dept.pk, "主播", Assignment.EmploymentType.REGULAR))
    confirm_wage_standard(record_wage_standard(
        employee_id=job.employee_id, employment_id=job.pk, valid_from=MONTH, source_system_code="MANUAL",
        source_record_key=f"WAGE-{key}", source_version_key="1", items=wage_items or [{"item_code":"BASIC","item_name_snapshot":"基本工资",
            "amount":"1000","attendance_policy_code":"PRORATE"}],
    ).pk)
    if with_attendance:
        confirm_attendance_month(record_attendance_month(
            employee_id=job.employee_id, employment_id=job.pk, period_month=MONTH, unit_code="DAY",
            required_units="20", credited_units="20", source=AttendanceSource("MANUAL", f"ATT-{key}", "1"),
        ).pk)
    social = confirm_social_input(record_social_input(employee_id=job.employee_id, period_month=MONTH,
        source_system_code="FINANCE", source_record_key=f"SOC-{key}", source_version_key="1",
        personal_amount="100", employer_amount="200", **(social_details or {})).pk)
    return job, Assignment.objects.get(employment=job), social


def create_projects(job, department, other_department):
    brand = BrandClient.objects.create(name="合成客户", client_code="WEBPAY-C7201", code_month=MONTH, sequence_no=7201,
                                       create_request_key="sample-client", create_request_fingerprint="a"*64)
    projects = []
    for n, (dept, days) in enumerate([(department, range(2,5)), (other_department, range(5,12))], 1):
        project = Project.objects.create(client=brand, department=dept, name=f"工资分摊项目{n}", starts_on=MONTH,
                                         project_code=f"WEBPAY-P{n}", sequence_no=7200+n, code_month=MONTH,
                                         create_request_key=f"webpay-project-{n}", create_request_fingerprint="b"*64)
        projects.append(project)
        ProjectVersion.objects.create(project=project, revision_no=1, department=dept, department_name_snapshot=dept.name,
                                      project_name_snapshot=project.name, project_status_code=project.status_code,
                                      effective_from_at=datetime(2026,11,1,tzinfo=ZONE), recorded_at=timezone.now())
        room = ProjectRoom.objects.create(project=project, room=LiveRoom.objects.create(room_code=str(7200+n), name=f"间{n}"),
                                          valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
        member = record_project_member(project_id=project.pk, project_room_id=room.pk, role_code="HOST",
                                       employee_id=job.employee_id, valid_from=MONTH)
        for day in days:
            start = datetime(2026,11,day,8,tzinfo=ZONE)
            end = start + timedelta(hours=10)
            live = confirm_live_session(record_live_session(project_room_id=room.pk, session_key=f"L-{day}",
                actual_start_at=start, actual_end_at=end, business_date=start.date()).pk)
            confirm_live_participant(record_live_participant(session_id=live.pk, member_id=member.pk,
                employee_id=job.employee_id, role_code="HOST", joined_at=start, left_at=end).pk)
    return projects


def seed_processing_browser():
    """提供工资标准、社保及实播，由岗位账号在浏览器办理出勤、工资与分摊。"""
    department = Department.objects.create(code="BROWSER-PAY", name="浏览器计薪部门")
    other = Department.objects.create(code="BROWSER-OPS", name="浏览器分摊部门")
    # 留下已调岗且已离职的历史工资样本；该人本月的原岗位、工资标准和核签出勤供 HR 补算。
    past_month = date(2024, 10, 1)
    past = hire_employee(full_name="历史试算样本", employee_no="HIST-PAY", hired_on=past_month,
        assignment=AssignmentDetails(department.pk, "主播", Assignment.EmploymentType.REGULAR))
    confirm_wage_standard(record_wage_standard(employee_id=past.employee_id, employment_id=past.pk,
        valid_from=past_month, source_system_code="MANUAL", source_record_key="HIST-PAY-WAGE", source_version_key="1",
        items=[{"item_code":"BASIC", "item_name_snapshot":"基本工资", "amount":"1000", "attendance_policy_code":"PRORATE"}]).pk)
    transfer_assignment(employment_id=past.pk, effective_on=date(2024, 10, 14), change_reason="月中调岗",
        assignment=AssignmentDetails(department.pk, "运营", Assignment.EmploymentType.REGULAR))
    leave_employment(employment_id=past.pk, left_on=date(2024, 10, 29))
    confirm_attendance_month(record_attendance_month(employee_id=past.employee_id, employment_id=past.pk,
        period_month=past_month, unit_code="DAY", required_units="20", credited_units="18",
        source=AttendanceSource("MANUAL", "HIST-PAY-ATT", "1")).pk)
    # 单独的工资标准实操样本：工资构成由普通 HR 在浏览器填写。
    wages = hire_employee(full_name="分项薪标样本", employee_no="WAGE-EDGE", hired_on=MONTH,
        assignment=AssignmentDetails(department.pk, "专员", Assignment.EmploymentType.REGULAR))
    confirm_attendance_month(record_attendance_month(employee_id=wages.employee_id, employment_id=wages.pk,
        period_month=MONTH, unit_code="DAY", required_units="20", credited_units="18",
        source=AttendanceSource("MANUAL", "EDGE-WAGE-ATT", "1")).pk)
    source_items = [{"insurance_code": code, "payer_code": payer, "amount": amount}
                    for code, personal, employer in (("PENSION","80","160"),("MEDICAL","20","35"),("UNEMPLOYMENT","0","5"))
                    for payer, amount in (("PERSONAL",personal),("EMPLOYER",employer))]
    # 三项月工资合计 1000 元，六项补贴合计 100 元；18/20 天的出勤对应应发 1000 元。
    from apps.hr.services.wage_entry import ITEMS
    wage_items = [{"item_code":code, "item_name_snapshot":label, "attendance_policy_code":policy,
                   "amount":amount, "display_order":index}
                  for index, ((code, (label, policy)), amount) in enumerate(zip(
                      ITEMS.items(), ("700","200","100","30","20","10","15","20","5"), strict=True), 1)]
    job, _, social = create_employee("WEBPAY", department, with_attendance=False, wage_items=wage_items, social_details={
        "source_reference": "WEBPAY-社保原账单", "contribution_base": "5000", "detail_level_code": "ITEMIZED",
        "items": source_items})
    first, second = create_projects(job, department, other)
    # 单项目停播样本由 PM 从已确认的人员成本办理，HR 的本次工作流仍只处理 WEBPAY。
    from apps.hr.services.employee_costs import confirm_employee_month_cost, prepare_employee_month_cost
    from apps.hr.services.payroll import confirm_payroll_gross
    from apps.hr.services.payroll_processing import trial_for_assignment
    paused, assignment, bill = create_employee("IDLEHOST", other)
    gross = confirm_payroll_gross(trial_for_assignment(assignment, MONTH, {}, None).pk)
    confirm_employee_month_cost(prepare_employee_month_cost(employee_id=paused.employee_id,
        period_month=MONTH, payroll_record_ids=[gross.pk], social_input_id=bill.pk).pk)
    record_project_member(project_id=second.pk, project_room_id=second.room_links.get().pk,
                          employee_id=paused.employee_id, role_code="HOST", valid_from=MONTH)
    from apps.pm.services.finance_inputs import confirm_expense_input, record_expense_input
    confirm_expense_input(record_expense_input(
        project_id=first.pk, expense_key="WEBPAY-EXP", period_month=MONTH, expense_category_code="RENT",
        assignment_code="DIRECT", amount="50", source_record_key="WEBPAY-EXP",
        source_system_code="FINANCE", source_version_key="1",
    ).pk)
    # 同月另一笔租金财务已在两个项目间分配；月结只采用本项目 30 元。
    from apps.pm.services.expense_allocation import confirm_expense_allocation, record_expense_allocation
    shared = confirm_expense_input(record_expense_input(expense_key="WEBPAY-SHARED", period_month=MONTH,
        expense_category_code="RENT", assignment_code="SHARED", amount="100", allocation_basis="合成租赁明细",
        allocation_rule_version="1", source_record_key="WEBPAY-SHARED", source_system_code="FINANCE",
        source_version_key="1").pk)
    confirm_expense_allocation(record_expense_allocation(expense_input_id=shared.pk,request_key="WEBPAY-RENT",
        basis="已核对各项目份额", shares=[{"project_id":first.pk,"amount":"30"},{"project_id":second.pk,"amount":"70"}]).pk)
    return social.pk
