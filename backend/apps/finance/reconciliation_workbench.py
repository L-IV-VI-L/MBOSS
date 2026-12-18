"""项目月度对账。对账字段和来源台账金额都须在同一个项目部门获得授权。"""
from rest_framework.response import Response
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import operating_settlements
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .income_workbench import report_month
from .invoice_models import Invoice
from .models import Receivable
from .services.reconciliation import income_total, invoice_total, last_day, receivable_totals, receipts_total


class Reconciliation(ResourceAPIView):
    resource_code = "finance.reconciliation"
    action_map = {"get": "view"}

    def present(self, project, month, *, details=False):
        end = last_day(month)
        output = self.policy.read_fields(self.resource_code, "view", project)
        owner = Ownership(department_id=project.department_id)
        values = {"id": project.pk, "project_name": project.name, "period_month": month}

        def may_read(result, resource, fields):
            # 两个字段都在同一归属内检查，禁止借明文汇总反推受限来源或对象。
            if output[result] == "HIDDEN":
                return False
            try:
                states = self.policy.read_fields(resource, "view", owner)
            except PolicyDenied:
                return False
            if any(states[key] != "PLAIN" for key in fields):
                return False
            if output[result] == "MASKED":
                values[result] = "***"
                return False
            return True

        def sources(resource, model):
            return self.policy.scope(resource, "view").filter(model.objects.filter(project=project))

        income_fields = ("settlement_amount", "settled_at", "status_code")
        if may_read("month_income", "finance.income", income_fields):
            incomes = operating_settlements(sources("finance.income", SettlementFeedback), month)
            old_departments = incomes.filter(status_code="CONFIRMED", confirmed_department_id__isnull=False).exclude(
                confirmed_department_id=project.department_id).order_by().values_list("confirmed_department_id",flat=True).distinct()
            # 两部门可见字段可以不同，当前部门的金额权不能补齐旧结算的金额权。
            previous = (self.policy.read_fields("finance.income","view",Ownership(department_id=dept)) for dept in old_departments)
            if all(all(states[key]=="PLAIN" for key in income_fields) for states in previous):
                values["month_income"] = income_total(incomes, month)
        if may_read("month_invoiced", "finance.invoice", ("gross_amount", "exception_kind", "issued_on", "cancellation_on", "status_code")):
            values["month_invoiced"] = invoice_total(sources("finance.invoice", Invoice), month, end)
        if may_read("month_cash", "finance.receipt", ("collection_amount", "occurred_at", "status_code")):
            values["month_cash"] = receipts_total(sources("finance.receipt", SettlementFeedback), month, end)
        applied = may_read("month_applied", "finance.receivable", ("movements", "kind", "effective_on", "amount", "status_code"))
        balance = may_read("closing_balance", "finance.receivable", ("balance", "status_code"))
        if applied or balance:
            values.update(receivable_totals(sources("finance.receivable", Receivable), month, end, applied=applied, balance=balance))
        projected=self.policy.project(self.resource_code, "view", project, values)
        required=("month_cash","month_invoiced","month_applied","closing_balance")
        if output["received_unbilled"]!="HIDDEN" and all(output[key]=="PLAIN" and key in values for key in required):
            from .services.cash_invoice_reconciliation import cash_invoice_report
            def authorize(resource,row,fields):
                states=self.policy.read_fields(resource,"view",row)
                if any(states.get(field)!="PLAIN" for field in fields):
                    raise PolicyDenied("field")
            try:
                result=cash_invoice_report(project,month,end,authorize,details=details)
            except PolicyDenied:
                result=None
            if result is not None:
                projected["received_unbilled"]=result["received_unbilled"] if output["received_unbilled"]=="PLAIN" else "***"
                if details and output["received_unbilled"]=="PLAIN":
                    projected["cash_invoice"]=result
        return projected

    @projected_list
    def get(self, request, pk=None):
        if "period_month" in request.query_params:
            self.policy.require_query_fields(self.resource_code, "view", ("period_month",))
        month = report_month(request)
        scope = self.policy.scope(self.resource_code, "view")
        if pk is not None:
            validate_query(request, ("period_month",))
            return Response(self.present(scope.get(Project.objects.all(), pk), month,details=True),
                            headers={"Cache-Control":"private, no-store"})
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "period_month")
        rows = pager.paginate_queryset(scope.filter(Project.objects.all()), request)
        return pager.get_paginated_response([self.present(row, month) for row in rows])
