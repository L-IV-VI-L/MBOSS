"""为月结实操准备两张等额、凭据号不同的销售费用原单及一个可填报的部门经理。"""
from datetime import date, datetime
import secrets
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone

from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.models import ManualExpense
from apps.finance.services.manual_expenses import confirm as confirm_manual_expense
from apps.hr.models import Assignment, Employee
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from apps.pm.models import Client, Project, ProjectMember, ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.tests.test_month_results import MonthResultTests


def seed_sales_close(admin, catalog, *, code="SALES-CLOSE", sequence=9785, department=None, client=None, with_payment=False):
    month = date(2026, 11, 1)
    start = timezone.make_aware(datetime(2026, 11, 1))
    with transaction.atomic():
        if department is None:
            department = Department.objects.create(code=code, name="项目销售费用核对部")
        if client is None:
            client = Client.objects.create(client_code=code, name="销售费用验收客户", code_month=month,
                sequence_no=sequence, create_request_key=code, create_request_fingerprint="a"*64)
        project = Project.objects.create(client=client, department=department, project_code=code,
            name="销售费用核对·"+code, code_month=month, sequence_no=sequence, starts_on=month,
            create_request_key=code, create_request_fingerprint="b"*64)
        ProjectVersion.objects.create(project=project, revision_no=1, department=department,
            project_name_snapshot=project.name, department_name_snapshot=department.name,
            project_status_code=project.status_code, effective_from_at=start, recorded_at=start)
        job = hire_employee(full_name="销售核对部门经理", employee_no=code+"-M", hired_on=month,
            assignment=AssignmentDetails(department.pk, "部门经理", Assignment.EmploymentType.REGULAR))
        ProjectMember.objects.create(project=project, employee_id=job.employee_id, role_code="MANAGER",
            valid_from=month, status_code="CONFIRMED", confirmed_at=timezone.now())
        context = SimpleNamespace(project=project, department=department, month=month, next_month=date(2026, 12, 1))
        MonthResultTests._settlement(context, feedback_key=code, financial_record_key=code,
            source_record_key=code, settlement_amount="12000.00")
        cost = MonthResultTests._employee_cost(context, Employee.objects.create(full_name="销售核对项目员工"), "1000.00")
        batch = record_labor_allocation_batch(batch_code=code, period_month=month, rule_version="QA",
            coverage_code="COMPANY", sources=[{"employee_month_cost_id":cost.pk, "personnel_group_code":"PM",
            "basis_note":"本项目的模拟人工", "destinations":[{"project_id":project.pk, "allocated_amount":"1000.00"}]}])
        confirm_labor_allocation_batch(batch.pk)
        for suffix, subject in (("-AD","DOUYIN_ADS"), ("-PROMO","SALES_OTHER")):
            original = ManualExpense.objects.create(entity_name=code, voucher_no=code+suffix, voucher_line=1,
                period_month=month, expense_subject=subject, amount="500.00", bearer_code="PROJECT",
                project=project, department=department, project_name=project.name, department_name=department.name,
                source_reference="本月推广凭据 "+code+suffix, created_by=admin)
            confirm_manual_expense(original, admin)
    credentials = {"MBOSS_E2E_SALES_CODE":code}
    rights = {
        "MANAGER": {"pm.project":"view register_sales_expense"},
        "FINANCE": {"pm.project":"view", "pm.close_review":"view close_month", "pm.month_result":"view",
                    "finance.manual_expense":"view"},
    }
    if with_payment:
        from apps.finance.models import FinancialAction
        from apps.finance.services.maintenance import update_expense
        from apps.finance.services.reimbursements import record_reimbursement
        rights["FINANCE"].update({"finance.manual_expense":"view revise confirm", "finance.reimbursement":"view"})
        with transaction.atomic():
            claim = record_reimbursement(company_name=code, department_id=department.pk, applicant_id=job.employee_id,
                reimbursement_date=month, voucher_no=code+"-REQ", attachment_count=0, request_key=code+"-REQ",
                lines=[{"project_id":project.pk, "category_code":"SALES", "subcategory_code":"OTHER",
                        "remark":"本月推广", "amount":"500.00"}], actor_id=admin.pk)
            for step in ("submit","dept_approve","lead_approve","finance_approve","general_approve","pay_line"):
                event = FinancialAction.objects.create(resource="finance.reimbursement", object_id=claim.pk, action=step,
                    request_key=code+step, fingerprint="c"*64, from_state=claim.status_code, to_state=claim.status_code,
                    created_by=admin, updated_by=admin)
                data = {"approved_line_no":1,"paid_on":"2026-11-16","payment_reference":code+"-BANK",
                        "paid_amount":"500.00","expense_category_code":"OTHER"} if step=="pay_line" else {}
                update_expense(claim,step,data,event,admin)
                event.to_state = claim.status_code
                event.save(update_fields=("to_state","round_no","snapshot"))
        credentials["MBOSS_E2E_MATCH_CLAIM"] = str(claim.pk)
    for role, grants in rights.items():
        username = code.lower().replace("-","_")+"_"+role.lower()
        password = secrets.token_urlsafe(24)+"Aa1!"
        actor = create_operator(admin=admin, catalog=catalog, username=username, password=password,
            department=department, department_ids=(department.pk,), rights=grants, menus=set(grants))
        if role == "MANAGER":
            Employee.objects.filter(pk=job.employee_id).update(account=actor)
        credentials["MBOSS_E2E_SALES_"+role] = username
        credentials["MBOSS_E2E_SALES_"+role+"_PASSWORD"] = password
    return credentials, project
