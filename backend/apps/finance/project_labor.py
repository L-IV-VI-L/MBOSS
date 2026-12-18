"""财务项目人工成本报表的只读月度查询入口。"""
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.pm.workbench_params import report_months
from apps.rbac.api.base import ResourceAPIView
from .services.project_labor import REPORT, labor_report_rows, visible_month_results


class ProjectLaborReport(ResourceAPIView):
    """按业务月及双侧权限返回当前页和全月可见项目合计。"""
    resource_code = REPORT
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "period_month")
        validate_query(request, pager.allowed_query_params)
        month, = report_months(request)
        records = visible_month_results(self.policy, month)
        page_ids = set(pager.paginate_queryset(records.values_list("pk", flat=True), request))
        rows, totals = labor_report_rows(self.policy, records, page_ids)
        response = pager.get_paginated_response(rows)
        response.data.update(period_month=month.isoformat()[:7], totals=totals)
        record_read(actor=request.user, resource=REPORT, action="view")
        response["Cache-Control"] = "private, no-store"
        return response
