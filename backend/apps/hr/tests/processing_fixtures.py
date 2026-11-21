"""工资核算工作台及浏览器回归共用的合成源数据。"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone
from apps.hr.models import Assignment
from apps.hr.services.attendance import AttendanceSource, confirm_attendance_month, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department
from apps.pm.models import Client as BrandClient, LiveRoom, Project, ProjectRoom, ProjectVersion
from apps.pm.services.operations import confirm_live_participant, confirm_live_session, record_live_participant, record_live_session, record_project_member


MONTH = date(2026, 11, 1)
ZONE = ZoneInfo("Asia/Shanghai")



def create_employee(key, dept):
    job = hire_employee(full_name=f"合成{key}", employee_no=key, hired_on=MONTH,
                        assignment=AssignmentDetails(dept.pk, "主播", Assignment.EmploymentType.REGULAR))
    confirm_wage_standard(record_wage_standard(
        employee_id=job.employee_id, employment_id=job.pk, valid_from=MONTH, source_system_code="MANUAL",
        source_record_key=f"WAGE-{key}", source_version_key="1", items=[{"item_code":"BASIC","item_name_snapshot":"基本工资",
            "amount":"1000","attendance_policy_code":"PRORATE"}],
    ).pk)
    confirm_attendance_month(record_attendance_month(
        employee_id=job.employee_id, employment_id=job.pk, period_month=MONTH, unit_code="DAY",
        required_units="20", credited_units="20", source=AttendanceSource("MANUAL", f"ATT-{key}", "1"),
    ).pk)
    social = confirm_social_input(record_social_input(employee_id=job.employee_id, period_month=MONTH,
        source_system_code="FINANCE", source_record_key=f"SOC-{key}", source_version_key="1",
        personal_amount="100", employer_amount="200").pk)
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
    """提供已确认出勤、工资标准、社保及实播，工资与分摊由真实浏览器办理。"""
    department = Department.objects.create(code="BROWSER-PAY", name="浏览器计薪部门")
    other = Department.objects.create(code="BROWSER-OPS", name="浏览器分摊部门")
    job, _, social = create_employee("WEBPAY", department)
    first, _ = create_projects(job, department, other)
    from apps.pm.services.finance_inputs import (
        confirm_expense_input, confirm_settlement_feedback, record_expense_input, record_settlement_feedback,
    )
    confirm_settlement_feedback(record_settlement_feedback(
        project_id=first.pk, feedback_key="WEBPAY-INCOME", business_period_month=MONTH,
        settlement_period_month=date(2026,12,1), feedback_kind_code="SETTLEMENT",
        financial_record_key="WEBPAY-SETTLEMENT", occurred_at=datetime(2026,12,3,tzinfo=ZONE),
        source_record_key="WEBPAY-INCOME", source_version_key="1", source_system_code="FINANCE",
        recognized_income_amount="1000",
    ).pk)
    confirm_expense_input(record_expense_input(
        project_id=first.pk, expense_key="WEBPAY-EXP", period_month=MONTH, expense_category_code="RENT",
        assignment_code="DIRECT", amount="80", source_record_key="WEBPAY-EXP",
        source_system_code="FINANCE", source_version_key="1",
    ).pk)
    return social.pk
