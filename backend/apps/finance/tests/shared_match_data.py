"""两个项目共用一笔已付款差旅。另设一笔公司差旅，让普通财务从工作台核对三张手录凭据。"""
from datetime import date, datetime
from types import SimpleNamespace

from django.utils import timezone

from apps.finance.models import FinancialAction, ManualExpense, ReimbursementPaymentLine
from apps.finance.services.maintenance import update_expense
from apps.finance.services.manual_expenses import confirm as confirm_expense
from apps.finance.services.reimbursements import record_reimbursement
from apps.hr.models import Employee
from apps.pm.models import Project, ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.tests.test_month_results import MonthResultTests


def seed_shared_payment(admin, project, employee_id):
    """调用方已在事务内；所有原单沿用本轮唯一的验收主体及部门。"""
    code = project.project_code
    department = project.department
    month = date(2026,12,1)
    at = timezone.make_aware(datetime(2026,12,1))
    used = set(Project.objects.filter(code_month=month).values_list("sequence_no",flat=True))
    sequence = next(n for n in range(9600,9700) if n not in used)
    other = Project.objects.create(client=project.client,department=department,project_code=code+"-B",
        name="共享份额乙·"+code,code_month=month,sequence_no=sequence,starts_on=month,
        create_request_key=code+"-B",create_request_fingerprint="c"*64)
    ProjectVersion.objects.create(project=other,revision_no=1,department=department,project_name_snapshot=other.name,
        department_name_snapshot=department.name,project_status_code="ONGOING",effective_from_at=at,recorded_at=at)
    for target in (project,other):
        key = target.project_code+"-DEC"
        context = SimpleNamespace(project=target,department=department,month=month,next_month=date(2027,1,1))
        MonthResultTests._settlement(context,feedback_key=key,financial_record_key=key,source_record_key=key,
                                     occurred_at=at,settlement_amount="2000.00")
        cost = MonthResultTests._employee_cost(context,Employee.objects.create(full_name="分摊核对员工"),"100.00")
        labor = record_labor_allocation_batch(batch_code=key,period_month=month,rule_version="QA",coverage_code="COMPANY",
            sources=[{"employee_month_cost_id":cost.pk,"personnel_group_code":"PM","basis_note":"本项目归属",
                      "destinations":[{"project_id":target.pk,"allocated_amount":"100.00"}]}])
        confirm_labor_allocation_batch(labor.pk)
    claim = record_reimbursement(company_name=code,department_id=department.pk,applicant_id=employee_id,
        reimbursement_date=month,voucher_no=code+"-SHARED-REQ",attachment_count=0,request_key=code+"-SHARED-REQ",
        lines=[{"project_id":None,"category_code":"MANAGEMENT","subcategory_code":"TRAVEL","remark":label,"amount":amount}
               for label,amount in (("跨项目差旅","50.00"),("公司承担差旅","10.00"))],actor_id=admin.pk)

    def apply(action,key,data,reason=""):
        event = FinancialAction.objects.create(resource="finance.reimbursement",object_id=claim.pk,action=action,
            reason=reason,request_key=code+"-SH-"+key,fingerprint="d"*64,from_state=claim.status_code,
            to_state=claim.status_code,created_by=admin,updated_by=admin)
        update_expense(claim,action,data,event,admin)
        event.to_state = claim.status_code
        event.save(update_fields=("to_state","round_no","snapshot"))

    for action in ("submit","dept_approve","lead_approve","finance_approve","general_approve"):
        apply(action,action,{})
    for number, amount, suffix in ((1,"50.00","S"),(2,"10.00","C")):
        apply("pay_line","paid-"+suffix,{"approved_line_no":number,"paid_on":month.isoformat(),
            "payment_reference":code+"-BANK-"+suffix,"paid_amount":amount,"expense_category_code":"TRAVEL"})
    shared = ReimbursementPaymentLine.objects.get(approval__object_id=claim.pk,line_no=1)
    company = ReimbursementPaymentLine.objects.get(approval__object_id=claim.pk,line_no=2)
    for target,amount in ((project,"20.00"),(other,"30.00")):
        apply("share_payment","p"+str(target.pk),{"payment_line_id":shared.pk,"project_id":target.pk,"share_amount":amount},
              "按出差项目分摊本笔实付")
    apply("company_payment","company",{"payment_line_id":company.pk},"公司直接承担差旅")
    for suffix,target,amount in (("A",project,"20.00"),("B",other,"30.00"),("C",None,"10.00")):
        row = ManualExpense.objects.create(entity_name=code,voucher_no=code+"-SH-"+suffix,voucher_line=1,period_month=month,
            expense_subject="TRAVEL",project_detail="TRAVEL" if target else "",amount=amount,
            bearer_code="PROJECT" if target else "COMPANY",project=target,department=department if target else None,
            project_name=target.name if target else "",department_name=department.name if target else "",
            source_reference="财务独立登记的差旅凭据",created_by=admin)
        confirm_expense(row,admin)
    # 「其他」保留用途，缺少该主体的报表归类时只进入待核清单。
    pending = ManualExpense.objects.create(entity_name=code,voucher_no=code+"-OTHER",voucher_line=1,period_month=month,
        expense_subject="OTHER",amount="7.00",bearer_code="COMPANY",source_reference="用途已登记，报表科目待财务核对",
        created_by=admin)
    confirm_expense(pending,admin)
    return {"MBOSS_E2E_SHARED_MATCH":"1"}
