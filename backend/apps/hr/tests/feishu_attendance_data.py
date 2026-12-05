"""按飞书接口结构生成合成打卡结果，包含重复任务、漏卡和跨午夜的工作日。"""
from calendar import monthrange
from copy import deepcopy
from datetime import datetime, date, time, timedelta
import secrets
import json
from zoneinfo import ZoneInfo

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.payroll_inputs import confirm_wage_standard, record_wage_standard
from apps.org.models import Department


def simulated_response(number, month, *, corrected=False):
    zone = ZoneInfo("Asia/Shanghai")
    last = month.replace(day=monthrange(month.year,month.month)[1])
    def task(day, begin, hours, *, missing=False):
        key = number+"-"+day.strftime("%Y%m%d")
        start = datetime.combine(day,time(begin),zone)
        def clock(mark,when):
            return {"record_id":key+mark,"user_id":number,"check_time":str(int(when.timestamp()))}
        record = {"check_in_result":"Normal","check_in_record_id":key+"I","check_in_record":clock("I",start),
                  "check_out_result":"Lack" if missing else "Normal",
                  "check_in_result_supplement":"None","check_out_result_supplement":"None"}
        if not missing:
            record.update(check_out_record_id=key+"O",check_out_record=clock("O",start+timedelta(hours=hours)))
        return {"result_id":key,"user_id":number,"day":int(day.strftime("%Y%m%d")),"records":[record]}
    first = task(month,9,8)
    return {"code":0,"msg":"success","data":{"user_task_results":[first,deepcopy(first),
            task(month.replace(day=2),9,8,missing=not corrected),task(last,22,4)],
            "invalid_user_ids":[],"unauthorized_user_ids":[]}}


def seed_feishu_attendance(admin,catalog, *, dept=None, code="FS-ATT-EDGE"):
    """模拟人员只归专用部门，工资试算采用明确的测试工资标准。"""
    month = date(2026,11,1)
    if dept is None:
        dept=Department.objects.create(code=code,name="模拟飞书出勤部")
    job=hire_employee(full_name="验收出勤·"+code,employee_no=code,hired_on=month,
        assignment=AssignmentDetails(dept.pk,"运营",Assignment.EmploymentType.REGULAR))
    confirm_wage_standard(record_wage_standard(employee_id=job.employee_id,employment_id=job.pk,valid_from=month,
        items=[{"item_code":"BASIC","item_name_snapshot":"基本工资","amount":"6000","attendance_policy_code":"PRORATE"}],
        source_system_code="MANUAL",source_record_key=code,source_version_key="1").pk)
    username="hr_"+code.lower().replace("-","_")
    password=secrets.token_urlsafe(24)+"Aa1!"
    create_operator(admin=admin,catalog=catalog,username=username,password=password,department=dept,
        department_ids=(dept.pk,), rights={"hr.employee":"view","hr.attendance_month":"view create revise confirm sync_feishu",
            "hr.payroll_run":"view create"},
        menus={"hr.attendance_month","hr.payroll_run"})
    return {"MBOSS_E2E_FEISHU_USER":username,"MBOSS_E2E_FEISHU_PASSWORD":password,
            "MBOSS_E2E_FEISHU_NUMBER":code, "MBOSS_E2E_FEISHU_ASSIGNMENT":str(job.assignments.get().pk),
            "MBOSS_E2E_FEISHU_RESPONSE":json.dumps(simulated_response(code,month)),
            "MBOSS_E2E_FEISHU_CORRECTION":json.dumps(simulated_response(code,month,corrected=True))}
