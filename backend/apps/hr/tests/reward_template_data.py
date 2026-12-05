"""两个限期测试项目选择不同净结款口径；所有输入均为虚构数据。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta
import secrets

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.income import record_income
from apps.hr.models import Assignment
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectVersion
from apps.pm.services.finance_inputs import confirm_settlement_feedback
from apps.pm.services.operations import confirm_monthly_metric, record_monthly_metric, record_project_member


@transaction.atomic
def reward_sources(code, month, department, client, finance_net="68000"):
    last = month.replace(day=monthrange(month.year,month.month)[1])
    end = last + timedelta(days=1)
    if department is None:
        department = Department.objects.create(code=code,name="专项方案验收部门")
    if client is None:
        client = Client.objects.create(client_code=code,name="专项模拟客户",code_month=month,sequence_no=9520,
                                       create_request_key=code,create_request_fingerprint="a"*64)
    job = hire_employee(full_name="测试经理"+code[-4:],employee_no=code,hired_on=month,
                        assignment=AssignmentDetails(department.pk,"部门经理",Assignment.EmploymentType.REGULAR))
    base = Project.objects.filter(code_month=month).aggregate(n=Max("sequence_no"))["n"] or 0
    env = {"MBOSS_E2E_REWARD_MONTH":month.strftime("%Y-%m"),"MBOSS_E2E_REWARD_CODE":code}
    at = timezone.make_aware(datetime.combine(month,time.min))
    for i,label in enumerate(("财务净额","结款减消耗"),1):
        key = f"{code}-{i}"
        project = Project.objects.create(client=client,department=department,name=code+"·"+label,starts_on=month,ends_on=last,
            project_code=key,code_month=month,sequence_no=base+i,create_request_key=key,create_request_fingerprint="b"*64)
        version = ProjectVersion.objects.create(project=project,revision_no=1,effective_from_at=at,department=department,
            department_name_snapshot=department.name,project_name_snapshot=project.name,project_status_code="ONGOING",recorded_at=at)
        record_project_member(project_id=project.pk,employee_id=job.employee_id,role_code="MANAGER",valid_from=month,valid_to=end)
        metric = record_monthly_metric(project_id=project.pk,project_version_id=version.pk,period_month=month,
            source_system_code="BRAND_STATEMENT",source_record_key=key,source_version_key="1",source_line_key="ROOT",
            live_duration_seconds=None,total_ad_spend="30000",final_gsv="250000",gsv_confirmation_note="模拟对账单",
            input_manifest={"basis":"本测试项目整月投放消耗"})
        confirm_monthly_metric(metric.pk)
        receipt = record_income(project.pk,key,{"business_period_month":month.isoformat(),"settlement_period_month":month.isoformat(),
            "settled_at":at.isoformat(),"recognized_income_amount":"100000","settlement_amount":"100000",
            "net_settlement_amount":finance_net,"source_reference":"模拟整月结款原单"},actor_id=None)
        confirm_settlement_feedback(receipt.pk)
        env[f"MBOSS_E2E_REWARD_PROJECT_{i}"] = str(project.pk)
        env[f"MBOSS_E2E_REWARD_RECEIPT_{i}"] = str(receipt.pk)
    leave_employment(employment_id=job.pk,left_on=last,leave_reason="单月模拟任用期满")
    return department, env


def seed_reward_templates(admin,catalog,*,code="QA-REWARD",month=date(2023,5,1),department=None,client=None):
    department,env = reward_sources(code,month,department,client,finance_net="67900")
    rights = {"hr.commission_scheme":"view create","hr.scheme_choice":"view create","pm.project":"view",
              "pm.project_room":"view","pm.member":"view","hr.project_plan":"view review_month",
              "hr.employee":"view","pm.month_metric":"view","finance.income":"view"}
    for suffix,grants,menus in (("hr",rights,{"hr.commission_scheme","pm.project"}),
            ("fin",{"finance.income":"view revise confirm","pm.project":"view"},{"finance.income"})):
        password = secrets.token_urlsafe(22)+"Aa1!"
        user = code.lower().replace("-","_")+"_"+suffix
        create_operator(admin=admin,catalog=catalog,username=user,password=password,department=department,department_ids=(department.pk,),
                        rights=grants,menus=menus)
        env[f"MBOSS_E2E_REWARD_{suffix.upper()}_USER"] = user
        env[f"MBOSS_E2E_REWARD_{suffix.upper()}_PASSWORD"] = password
    return env
