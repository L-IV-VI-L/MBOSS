"""按实际结款月、项目及原结算部门查询经营收入和原单明细。"""
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .models import Project
from .revenue_board_declaration import RESOURCE
from .services.revenue_board import revenue_facts, revenue_summary
from .workbench_params import report_months


SOURCE = "finance.income"
PROJECT_FIELDS = {"project_name": "name", "department_name": "department_id", "project_status": "status_code"}


def query_field(policy, resource, field):
    """跨项目的总额和可筛选字段都要求整份可见范围有明文读权。"""
    try:
        policy.require_query_fields(resource, "view", (field,))
    except PolicyDenied as error:
        if error.reason not in {"action", "field", "module"}:
            raise
        return False
    return True


class RevenuePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "end_month", *PROJECT_FIELDS)


def board_filters(query, fields):
    filters = {}
    for key, limit in (("project_name", 128), ("department_name", 64), ("project_status", 32)):
        if key not in query:
            continue
        if key not in fields:
            raise PolicyDenied("field")
        value = query[key].strip()
        if not 1 <= len(value) <= limit:
            raise ValidationError("请输入有效的查询条件。")
        if key == "project_status" and value not in Project.Status.values:
            raise ValidationError("请选择有效的项目状态。")
        filters[key if key == "project_status" else key + "__icontains"] = value
    return filters


class RevenueBoard(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, RevenuePagination.allowed_query_params)
        self.policy.require_query_fields(RESOURCE, "view", ("period_month", "project_id"))
        self.policy.require_query_fields(SOURCE, "view", ("settled_at", "project_id", "status_code"))
        fields = {name for name, source in PROJECT_FIELDS.items() if query_field(self.policy, RESOURCE, name)
                  and query_field(self.policy, "pm.project", source)}
        months = report_months(request)
        rows = revenue_facts(self.policy, months, fields, board_filters(request.query_params, fields))
        pager = RevenuePagination()
        page = pager.paginate_queryset(rows.select_related("project").order_by("-occurred_at", "project_id", "pk"), request)
        result = []
        for item in page:
            source = self.policy.read_fields(SOURCE, "view", item)
            values = {"id": item.pk, "period_month": timezone.localdate(item.occurred_at).replace(day=1), "project_id": item.project_id}
            values.update({key: getattr(item, key) for key in fields})
            if source["settlement_no"] == "PLAIN":
                values["settlement_no"] = item.financial_record_key
            if source["settlement_amount"] == "PLAIN":
                values["recognized_income"] = None if item.duplicate else item.settlement_amount
            result.append(self.policy.project(RESOURCE, "view", item, values))
        response = pager.get_paginated_response(result)
        response.data["filter_fields"] = sorted(fields)
        if query_field(self.policy, RESOURCE, "recognized_income") and query_field(self.policy, SOURCE, "settlement_amount"):
            response.data["summary"] = revenue_summary(rows, len(months))
        record_read(actor=request.user, resource=RESOURCE, action="revenue_board.view")
        response["Cache-Control"] = "private, no-store"
        return response


urlpatterns = [path("revenue-board/", RevenueBoard.as_view())]
