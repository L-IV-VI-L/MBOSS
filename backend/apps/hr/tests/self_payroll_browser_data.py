"""隔离浏览器用的两名同部门员工、两期工资和本人只读账号。关联由管理员在页面办理。"""
import secrets
from datetime import date

from apps.core.models import User
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment
from apps.hr.services.attendance import AttendanceSource, record_attendance_month
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll import (FeedbackSource, confirm_payroll_gross, confirm_payroll_net, create_payroll_batch,
                                      confirm_payroll_adjustment, prepare_payroll, record_payroll_adjustment, record_tax_feedback)
from apps.hr.services.payroll_inputs import confirm_social_input, confirm_wage_standard, record_social_input, record_wage_standard
from apps.org.models import Department
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations


def seed_self_payroll(admin, catalog):
    """账号预授本人范围，部门相同、显示名称相同，工资结果必须由显式员工绑定区分。"""
    department = Department.objects.create(code="SELF-PAY", name="个人工资联验部")
    role = create_role(actor=admin, catalog=catalog, code="browser_employee_pay", name="联验本人工资", protected=True)
    fields = ("period_month","employee_no","employee_name","gross_amount","personal_social_amount","tax_amount","net_amount")
    replace_authorizations(actor=admin, catalog=catalog, role_id=role.pk, menus=("hr.payroll.menu.manage",),
        grants=(GrantRule("hr.payroll.action.view","SELF",fields=tuple(FieldRule("hr.payroll.field."+key,"PLAIN")
                                                                      for key in fields)),))
    reviewer_password = secrets.token_urlsafe(24)+"Aa1!"
    create_operator(admin=admin, catalog=catalog, username="browser_calendar_reviewer", password=reviewer_password,
                    department=department, department_ids=(department.pk,), menus=("hr.employee", "hr.payroll"),
                    rights={"hr.employee":"view", "hr.payroll":"view"},
                    read_fields={"hr.employee":{"full_name","employee_no","employee_id"},
                                 "hr.payroll":{"employee_no","period_month","currency_code","gross_amount","net_amount"}})
    credentials = {"MBOSS_E2E_CALENDAR_PASSWORD":reviewer_password}
    may, june, july = date(2025,5,1), date(2025,6,1), date(2025,7,1)
    batches = [create_payroll_batch(batch_code=f"SELF-PAY-{month:%m}",period_month=month,business_period_start=month,
                                    business_period_end=end) for month,end in ((may,june),(june,july))]
    for code, name, amount in (("a","甲","1600"),("b","乙","2000")):
        password = secrets.token_urlsafe(24)+"Aa1!"
        account = User.objects.create_user("browser_self_"+code,password,department=department,
                                          display_name="员工同名样本",must_change_password=False)
        assign_role(actor=admin,catalog=catalog,role_id=role.pk,user_id=account.pk)
        credentials["MBOSS_E2E_SELF_"+code.upper()+"_PASSWORD"] = password
        job = hire_employee(full_name="本人查询"+name,employee_no="SELF-"+code.upper(),hired_on=may,
            assignment=AssignmentDetails(department.pk,"专员",Assignment.EmploymentType.REGULAR))
        confirm_wage_standard(record_wage_standard(employee_id=job.employee_id,employment_id=job.pk,valid_from=may,
            items=[{"item_code":"BASIC","item_name_snapshot":"基本工资","attendance_policy_code":"PRORATE","amount":amount}],
            source_system_code="MANUAL",source_record_key=job.employee_no,source_version_key="1").pk)
        for batch in batches:
            month = batch.period_month
            key = f"{job.employee_no}-{month:%Y%m}"
            attendance = record_attendance_month(employee_id=job.employee_id, employment_id=job.pk, period_month=month,
                unit_code="DAY", required_units="20",credited_units="20",source=AttendanceSource("MANUAL",key,"1"),confirm=True)
            adjustments = []
            if code == "a" and month == may:
                # 真实正负两笔均计入，便于核对原工资和汇总方向。
                for category, value in (("REWARD", "25.31"), ("PENALTY", "-25.31")):
                    item = record_payroll_adjustment(employment_id=job.pk, period_month=month, category_code=category,
                        amount=value, reason="核对本笔工资加减项", source=FeedbackSource("MANUAL", key+"-"+category, "1"))
                    adjustments.append(confirm_payroll_adjustment(item.pk).pk)
            trial = prepare_payroll(batch_id=batch.pk,employment_id=job.pk,attendance_id=attendance.pk,
                                    adjustment_ids=adjustments)
            if code=="b" and month==june:
                continue  # 乙的六月工资保持草稿，不能进入个人工资结果。
            gross = confirm_payroll_gross(trial.pk)
            social = confirm_social_input(record_social_input(employee_id=job.employee_id,period_month=month,
                source_system_code="FINANCE",source_record_key=key,source_version_key="1",personal_amount="100",employer_amount="200").pk)
            tax = record_tax_feedback(payroll_id=gross.pk,gross_fingerprint=gross.gross_fingerprint,
                                      tax_amount="20" if month==may else "40",source=FeedbackSource("FINANCE",key,"1"))
            confirm_payroll_net(gross.pk,social_input_id=social.pk,tax_input_id=tax.pk)
    return credentials
