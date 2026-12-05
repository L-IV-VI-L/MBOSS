"""为接口和浏览器生成同一笔真实计算的利润提成，数据仅在隔离测试库生成。"""
from types import SimpleNamespace

from apps.hr.models import Employee
from apps.hr.tests.test_custom_commission_month import END, MONTH, confirmed, publish
from apps.pm.models import ProjectVersion
from apps.pm.services.allocations import confirm_labor_allocation_batch, record_labor_allocation_batch
from apps.pm.services.month_results import confirm_month_result, record_month_result
from apps.pm.tests.test_month_results import MonthResultTests


def seed_profit(fixture):
    project = fixture.projects[0]
    data = SimpleNamespace(project=project, department=project.department, month=MONTH, next_month=END)
    original = MonthResultTests._settlement(data, settlement_amount="10030.00")
    cost = MonthResultTests._employee_cost(data, Employee.objects.create(full_name="项目原有人工"), "30.00")
    batch = confirm_labor_allocation_batch(record_labor_allocation_batch(batch_code="PROFIT-COST-BASIS",
        period_month=MONTH, rule_version="CHECKED", coverage_code="COMPANY", sources=[{
            "employee_month_cost_id": cost.pk, "personnel_group_code":"PM", "basis_note":"项目明确承担的工资",
            "destinations":[{"project_id":project.pk, "allocated_amount":"30.00"}]}]).pk)
    selection = dict(project_id=project.pk, project_version_id=ProjectVersion.timeline.filter(project=project).first().pk,
        period_month=MONTH, settlement_feedback_ids=[original.pk], allocation_batch_id=batch.pk,
        include_sales_expense=True, complete_cost_components=["BUSINESS_COST", "MANAGEMENT_COST", "SALES_COST"])
    result = confirm_month_result(record_month_result(**selection).pk)
    publish(fixture.room_member, "10", source="PROJECT_NET_PROFIT")
    return confirmed(fixture.room_member), result, selection
