"""经营报表中的费用归集与原单查询。科目小计覆盖本次主体及月份的全部可见来源。"""
from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.pm.workbench_params import report_months
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .services.expense_mappings import ITEMS
from .services.monthly_expense_report import REPORT, monthly_report


class MonthlyExpenses(ResourceAPIView):
    resource_code = REPORT
    action_map = {"get":"view"}

    @projected_list
    def get(self,request):
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params,"period_month","entity","item","status")
        validate_query(request,pager.allowed_query_params)
        states = self.policy.read_fields(REPORT,"view",Ownership())
        if not all(states[k]=="PLAIN" for k in ("period_month","entity","summary","sources")):
            raise PolicyDenied("field")
        month, = report_months(request)
        entity = request.query_params.get("entity","").strip()
        item = request.query_params.get("item")
        status = request.query_params.get("status")
        if len(entity)>128 or (item is not None and item not in ITEMS) or status not in (None,"confirmed","pending"):
            raise ValidationError("请核对凭据主体、报表项目和归集状态。")
        rows,summary = monthly_report(self.policy,month,entity)
        selected = [r for r in rows if (not item or r["item_code"]==item) and (not status or r["status"]==status)]
        response = pager.get_paginated_response(pager.paginate_queryset(selected,request))
        response.data.update(period_month=month.isoformat()[:7],entity=entity,summary=summary)
        record_read(actor=request.user,resource=REPORT,action="monthly_expense_report")
        response["Cache-Control"] = "private, no-store"
        return response
