"""项目健康灯联验。两个普通账号的项目角色及生效区间均有实际记录。"""
import secrets
from datetime import timedelta

from django.utils import timezone
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectTerms, ProjectVersion
from apps.pm.services.operations import record_monthly_metric, confirm_monthly_metric
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback
from apps.pm.services.revenue_estimates import confirm_project_revenue_estimate, get_revenue_estimate_context, record_project_revenue_estimate


def seed_confirmed_estimate(project, month):
    """以同一条款和完整计费依据确认 7,000 元结款预估，供接口及浏览器验算。"""
    ProjectTerms.objects.create(project=project, valid_from=project.starts_on, revision_no=1,
        base_service_fee="2000", settlement_rate="0.05", terms_reference="项目合同", status_code="CONFIRMED", confirmed_at=timezone.now())
    context = get_revenue_estimate_context(project_id=project.pk, period_month=month)
    estimate = record_project_revenue_estimate(project_id=project.pk, period_month=month, layout_token=context["layout_token"],
        request_key=f"penalty-estimate-{project.pk}", inputs=[{"segment_key":context["layout"]["segments"][0]["key"],
        "method":"SETTLEMENT_RATE", "service_fee_amount":"2000", "service_fee_basis":"合同基础服务费",
        "basis_amount":"100000", "basis_reference":"合同结款基数"}])
    return confirm_project_revenue_estimate(project_id=project.pk, estimate_id=estimate.pk)


def seed_health_browser(admin, catalog):
    now = timezone.now()
    start = timezone.localdate() - timedelta(days=7)
    month = start.replace(day=1)
    department = Department.objects.create(code="HEALTH-DEMO", name="健康灯联验部")
    client = Client.objects.create(client_code="HEALTH-C", code_month=month, sequence_no=94001, name="健康灯样例客户",
                                   create_request_key="health-demo-client", create_request_fingerprint="c"*64)
    project = Project.objects.create(project_code="HEALTH-P", code_month=month, sequence_no=94001,
        name="健康灯复核样例", starts_on=start, department=department, client=client,
        create_request_key="health-demo-project", create_request_fingerprint="p"*64)
    ProjectVersion.objects.create(project=project, revision_no=1, department=department, department_name_snapshot=department.name,
        project_name_snapshot=project.name, project_status_code=project.status_code,
        effective_from_at=now-timedelta(days=7), recorded_at=now)
    business_month = timezone.localdate().replace(day=1)
    seed_confirmed_estimate(project, business_month)
    settlement = record_settlement_feedback(project_id=project.pk, business_period_month=business_month,
        settlement_period_month=business_month, occurred_at=now, feedback_kind_code="SETTLEMENT",
        feedback_key="PM15-SET", financial_record_key="PM15-SET", source_record_key="PM15-SET", source_version_key="1",
        recognized_income_amount="1000", settlement_amount="1000")
    confirm_settlement_feedback(settlement.pk)
    password = secrets.token_urlsafe(24)+"Aa1!"
    create_operator(admin=admin, catalog=catalog, username="penalty_ledger", password=password, department=department,
        department_ids=(department.pk,), menus=("finance.project_income",),
        rights={"finance.project_income":"view", "pm.project":"view", "finance.income":"view"})
    credentials = {"MBOSS_E2E_PENALTY_LEDGER_PASSWORD": password}
    # 对账使用独立品牌和上月经营报表，不与健康灯、扣罚或转部门场景共用项目。
    last_month = (business_month - timedelta(days=1)).replace(day=1)
    brand = Project.objects.create(project_code="GSV-DEMO", code_month=month, sequence_no=94501,
        name="品牌月结对账样例", starts_on=last_month, department=department, client=client,
        create_request_key="brand-statement-demo", create_request_fingerprint="a"*64)
    version = brand.versions.create(revision_no=1, department=department, department_name_snapshot=department.name,
        project_name_snapshot=brand.name, project_status_code=brand.status_code, recorded_at=now,
        effective_from_at=now.replace(year=last_month.year, month=last_month.month, day=1))
    confirm_monthly_metric(record_monthly_metric(project_id=brand.pk, project_version_id=version.pk, period_month=last_month,
        source_system_code="MANUAL", source_record_key="BRAND-GMV", source_version_key="1", source_line_key="ROOT",
        total_gmv="100000", total_ad_spend="300", live_duration_seconds=3600, input_manifest={}).pk)
    credentials.update(MBOSS_E2E_BRAND_PERIOD=last_month.strftime("%Y-%m"), MBOSS_E2E_BRAND_RECEIVED=timezone.localdate().isoformat())
    for key, role, label in (("lead","PROJECT_LEAD","项目负责人"), ("manager","MANAGER","部门经理")):
        password = secrets.token_urlsafe(24)+"Aa1!"
        user = create_operator(admin=admin, catalog=catalog, username="health_"+key, password=password,
            department=department, department_ids=(department.pk,), menus=("pm.project","pm.month_metric"),
            rights={"pm.project":"view propose_health approve_health reject_health register_sales_expense register_project_penalty register_brand_gsv",
                    "pm.month_metric":"view"})
        job = hire_employee(full_name="健康灯"+label, employee_no="HL-"+key, hired_on=start,
                            assignment=AssignmentDetails(department.pk,label,Assignment.EmploymentType.REGULAR))
        Employee.objects.filter(pk=job.employee_id).update(account=user)
        ProjectMember.objects.create(project=project, employee_id=job.employee_id, role_code=role, role_name_snapshot=label,
                                     valid_from=start, status_code="CONFIRMED", confirmed_at=now)
        brand.members.create(employee_id=job.employee_id, role_code=role, role_name_snapshot=label, valid_from=start,
                             status_code="CONFIRMED", confirmed_at=now)
        credentials["MBOSS_E2E_HEALTH_"+key.upper()+"_PASSWORD"] = password
    return credentials
