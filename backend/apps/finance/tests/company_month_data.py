"""以《经营管理月报》中的两个项目准备真实结款、月结和公司费用，金额与模拟表逐项对应。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import secrets
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.company_reports import RESOURCE, SOURCE_FIELDS
from apps.finance.expense_mapping_declaration import RESOURCE as MAPPING
from apps.finance.models import ManualExpense
from apps.finance.services import rent_rooms
from apps.finance.services.manual_expenses import confirm
from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Client,Project,ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch,record_labor_allocation_batch
from apps.pm.services.close_review import ClosingSources,COMPONENTS
from apps.pm.services.business_costs import register_cost
from apps.pm.services.operations import confirm_monthly_metric,record_monthly_metric
from apps.pm.tests.test_month_results import MonthResultTests
from apps.rbac.services.policy import for_user


def expense(admin,code,month,subject,amount,*,project=None,rooms=None,suffix=None):
    """保留财务凭据，并调用与逐笔原单一致的确认服务。"""
    row = ManualExpense.objects.create(entity_name=code,voucher_no=code+"-"+(suffix or subject),voucher_line=1,
        period_month=month,expense_subject=subject,bearer_code="ROOMS" if rooms else "PROJECT" if project else "COMPANY",
        amount=amount,project=project,project_name=project.name if project else "",department=project.department if project else None,
        department_name=project.department.name if project else "",project_detail="OTHER" if project else "",
        rent_rooms=rooms or [],source_reference="模拟经营月报原始凭据",created_by=admin)
    confirm(row,admin)
    return row


@transaction.atomic
def make_sources(admin,month,code,department,client):
    """只在专用测试期间创建单月项目，防止在后续公司月报中留下空项目。"""
    last = month.replace(day=monthrange(month.year,month.month)[1])
    if department is None:
        department = Department.objects.create(code=code,name="月报专用测试部门")
    if client is None:
        client = Client.objects.create(client_code=code,name="月报验收客户",code_month=month,sequence_no=9500,
                                      create_request_key=code,create_request_fingerprint="a"*64)
    versions = []
    for number,(label,income,base,gsv,rate,labor) in enumerate((("青禾","100000.00","3000","250000","2","11400.00"),
                                                              ("云帆","70000.00","1500","200000","1.5","10500.00")),1):
        key = f"{code}-{number}"
        project = Project.objects.create(client=client,department=department,project_code=key,code_month=month,sequence_no=9500+number,
            name=label+"·"+code,starts_on=month,ends_on=last,create_request_key=key,create_request_fingerprint="b"*64)
        at = timezone.make_aware(datetime.combine(month,time.min))
        version = ProjectVersion.objects.create(project=project,revision_no=1,department=department,project_name_snapshot=project.name,
            department_name_snapshot=department.name,project_status_code="ONGOING",effective_from_at=at,recorded_at=at)
        versions.append(version)
        context = SimpleNamespace(project=project,department=department,month=month,next_month=(last+timedelta(days=1)))
        MonthResultTests._settlement(context,feedback_key=key,financial_record_key=key,source_record_key=key,
            business_period_month=(month-timedelta(days=1)).replace(day=1),occurred_at=at+timedelta(days=7),settlement_amount=income)
        cost = MonthResultTests._employee_cost(context,Employee.objects.create(full_name="月报模拟员工"),labor)
        batch = record_labor_allocation_batch(batch_code=key,period_month=month,rule_version="QA",coverage_code="COMPANY",
            sources=[{"employee_month_cost_id":cost.pk,"personnel_group_code":"PM","basis_note":"项目月报模拟人工",
                      "destinations":[{"project_id":project.pk,"allocated_amount":labor}]}])
        confirm_labor_allocation_batch(batch.pk)
        metric = record_monthly_metric(project_id=project.pk,project_version_id=version.pk,period_month=month,
            source_system_code="BRAND_STATEMENT",source_record_key=key,source_version_key="1",source_line_key="ROOT",
            live_duration_seconds=None,input_manifest={"basis":"模拟品牌结算单"},final_gsv=gsv,gsv_confirmation_note="已确认")
        confirm_monthly_metric(metric.pk)
        register_cost(project,month,0,base,rate,"基础成本及按已确认 GSV 计算的比例支出",admin.pk)
    a,b = (v.project for v in versions)
    rooms = rent_rooms.prepare(for_user(admin),month,Decimal("12000"),[
        {"number":str(no),"use":"PROJECT","project_id":p.pk} for no,p in ((101,a),(102,a),(103,b))])
    expense(admin,code,month,"RENT_UTILITIES_RENOVATION","12000.00",rooms=rooms)
    for i,(project,subject,amount) in enumerate(((a,"MANAGEMENT_OTHER","300"),(a,"LIVE_PROPS_PURCHASE","220"),
        (a,"DOUYIN_ADS","8000"),(b,"OFFICE","400"),(b,"MANAGEMENT_OTHER","600"),(b,"SALES_OTHER","500"),
        (b,"TAX_SURCHARGE","500"),(None,"MANAGEMENT_OTHER","1000"),(None,"FINANCIAL_INTEREST","200"),(None,"NON_OPERATING","150"))):
        expense(admin,code,month,subject,amount,project=project,suffix="PAY-"+str(i+1))
    for version in versions:
        close = ClosingSources(version,month)
        data = {field:[f.row.pk for f in close.expenses if (f.component or "MANAGEMENT_COST")==component] for field,component in COMPONENTS.items()}
        close.close({**data,"source_digest":close.digest,"sales_treatment":"INCLUDE","cost_scope":"CHECKED"},admin.pk)
    return department


def seed_company_month(admin,catalog,*,month=date(2024,5,1),code="QA-MONTH",department=None,client=None,with_user=True):
    """业务原单先完整提交，普通财务角色由平台在自己的持久事务中创建。"""
    department = make_sources(admin,month,code,department,client)
    env = {"MBOSS_E2E_REPORT_MONTH":month.isoformat()[:7],"MBOSS_E2E_REPORT_CODE":code}
    if with_user:
        password = secrets.token_urlsafe(24)+"Aa1!"
        user = code.lower().replace("-","_")+"_finance"
        rights = {res:"view" for res in (*SOURCE_FIELDS,MAPPING)}
        rights[RESOURCE] = "view create"
        fields = {res:set(keys) for res,keys in SOURCE_FIELDS.items()}
        fields["finance.income"].add("settlement_no")
        fields[MAPPING] = {"id","entity_name","source_key","effective_month","item_code","revision_no"}
        create_operator(admin=admin,catalog=catalog,username=user,password=password,department=department,
            department_ids=(department.pk,),rights=rights,menus={RESOURCE,"finance.income","finance.manual_expense","pm.month_result"},
            company_resources=set(rights),read_fields=fields)
        env.update(MBOSS_E2E_REPORT_USER=user,MBOSS_E2E_REPORT_PASSWORD=password)
    return env
