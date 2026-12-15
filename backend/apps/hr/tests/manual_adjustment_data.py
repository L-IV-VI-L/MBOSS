"""为同一部门的登记人和审批人建立普通账号，并准备一笔正式确认的个人绩效。"""
import secrets
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.manual_adjustment_declaration import RESOURCE
from apps.hr.services.performance_results import calculate_performance_result, confirm_performance_result
from apps.hr.services.special_events import confirm_special_event, record_special_event


def manual_sample(job, month, department, admin, catalog):
    passwords = {}
    for key, actions in (("submitter", "view create confirm void_draft"), ("reviewer", "view confirm")):
        password = secrets.token_urlsafe(22) + "Aa1!"
        create_operator(admin=admin, catalog=catalog, username="manual_" + key, password=password,
                        department=department, department_ids=(department.pk,), menus=(RESOURCE,), rights={RESOURCE: actions})
        passwords[key] = password
    event = confirm_special_event(record_special_event(
        period_month=month, occurred_on=month, source_system_code="MANUAL", source_version_key="1",
        source_reference="个人专项确认单", beneficiary_employment_id=job.pk,
        event_type_code="MANUAL", source_record_key="hr-adjust-browser", manual_amount="300",
    ).pk)
    item = confirm_performance_result(calculate_performance_result(special_event_id=event.pk).pk)
    return item, passwords


def seed_manual_browser(admin, catalog):
    from datetime import date
    from apps.hr.models import Assignment
    from apps.hr.services.attendance import AttendanceSource, record_attendance_month
    from apps.hr.services.employment import AssignmentDetails, hire_employee
    from apps.hr.services.payroll import create_payroll_batch, prepare_payroll, confirm_payroll_gross
    from apps.hr.services.payroll_inputs import record_wage_standard, confirm_wage_standard, record_social_input, confirm_social_input
    from apps.org.models import Department

    month = date(2026,11,1)
    department = Department.objects.create(code="MANUAL-A", name="绩效复核样例部")
    job = hire_employee(full_name="调整复核样例",employee_no="PERF-A1",hired_on=month,
                        assignment=AssignmentDetails(department.pk,"总经理",Assignment.EmploymentType.REGULAR))
    item, passwords = manual_sample(job, month, department, admin, catalog)
    confirm_wage_standard(record_wage_standard(employee_id=job.employee_id, employment_id=job.pk,
        valid_from=month,source_system_code="MANUAL",source_record_key="manual-wage-browser",source_version_key="1",
        items=[{"item_code":"BASIC","item_name_snapshot":"基本工资","amount":"2000","attendance_policy_code":"PRORATE"}]).pk)
    attendance=record_attendance_month(employee_id=job.employee_id,employment_id=job.pk,period_month=month,
        source=AttendanceSource("MANUAL","manual-attendance-browser","1"),unit_code="DAY",
        required_units="20",credited_units="20",confirm=True)
    batch=create_payroll_batch(batch_code="MANUAL-BROWSER",period_month=month,business_period_start=month,
                               business_period_end=date(2026,12,1))
    confirm_payroll_gross(prepare_payroll(batch_id=batch.pk,employment_id=job.pk,
                                          attendance_id=attendance.pk,performance_ids=[item.pk]).pk)
    # 下一未结月保留真实出勤与社保，供普通 HR 和财务办理补发、回填个税及核对工资来源。
    following = date(2026,12,1)
    record_attendance_month(employee_id=job.employee_id, employment_id=job.pk, period_month=following,
        source=AttendanceSource("MANUAL","manual-dec-attendance","1"), unit_code="DAY",
        required_units="20", credited_units="20", confirm=True)
    confirm_social_input(record_social_input(employee_id=job.employee_id, period_month=following,
        source_system_code="FINANCE",source_record_key="manual-dec-social",source_version_key="1",
        personal_amount="100",employer_amount="200").pk)
    credentials = {"MBOSS_E2E_MANUAL_SUBMIT":passwords["submitter"],"MBOSS_E2E_MANUAL_REVIEW":passwords["reviewer"]}
    for name, rights, menus in (
        ("PAY", {"hr.payroll_run":"view create confirm_gross confirm_net", "hr.payroll":"view",
                 "hr.employee":"view", RESOURCE:"view"}, ("hr.payroll_run","hr.payroll")),
        ("TAX", {"hr.payroll_run":"view register_tax"}, ("hr.payroll_run",)),
    ):
        password = secrets.token_urlsafe(22) + "Aa1!"
        create_operator(admin=admin,catalog=catalog,username="manual_"+name.lower(),password=password,
                        department=department,department_ids=(department.pk,),rights=rights,menus=menus)
        credentials["MBOSS_E2E_MANUAL_"+name] = password
    return credentials
