"""按当前授权和月结冻结的品牌、部门、等级查询期间项目利润及排名。"""
from collections import defaultdict
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.urls import path
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from kit import money
from .declaration import RESULT_HISTORY
from .models import MonthResult
from .revenue_board_api import query_field
from .services.month_results import _latest_confirmed, month_result_source_reviews, month_result_review_payload
from .workbench_params import report_months


class ProfitPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "end_month", *RESULT_HISTORY)


class ProfitRanking(ResourceAPIView):
    resource_code = "pm.month_result"
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, ProfitPagination.allowed_query_params)
        months = report_months(request)
        self.policy.require_query_fields(self.resource_code, "view",
            ("period_month", "project_id", "profit_amount", "result_basis_code", "requires_source_review"))
        visible = [key for key in RESULT_HISTORY if query_field(self.policy, self.resource_code, key)]
        source_links = query_field(self.policy, self.resource_code, "id")
        rows = _latest_confirmed(MonthResult, ("project_id", "period_month")).filter(period_month__in=months)
        rows = self.policy.scope(self.resource_code, "view").filter(rows).select_related("project_version")
        project_name = None
        for key, field in RESULT_HISTORY.items():
            if key not in request.query_params:
                continue
            if key not in visible:
                raise PolicyDenied("field")
            value = request.query_params[key].strip()
            if not 1 <= len(value) <= (32 if key == "grade_code" else 128):
                raise ValidationError("请输入有效的项目名称、归属部门或历史等级。")
            lookup = field.replace(".", "__")
            if key == "project_name":
                project_name = value
            elif key == "grade_code":
                if value == "__ungraded__":
                    rows = rows.filter(Q(**{lookup:None}) | Q(**{lookup:""}))
                else:
                    rows = rows.filter(**{lookup:value})
            else:
                rows = rows.filter(**{lookup + "__icontains":value})
        # 名称用来从当前授权榜单定位品牌；部门、历史等级和期间决定参排范围。
        named_projects = None
        if project_name:
            named_projects = set(rows.filter(project_version__project_name_snapshot__icontains=project_name)
                                 .values_list("project_id", flat=True))
        # 同一项目在两个月的等级可能不同；先筛原月版本，再汇总命中的那些月份。
        grouped = defaultdict(list)
        rows = list(rows.order_by("project_id", "period_month"))
        reviews = month_result_source_reviews([row.pk for row in rows]) if rows else {}
        for row in rows:
            stale = month_result_review_payload(row, reviews.get(row.pk, []))["source_review_fields"]
            known = row.result_basis_code == MonthResult.Basis.CONFIRMED and "profit_amount" not in stale and row.profit_amount is not None
            item = {"month":row.period_month.strftime("%Y-%m"), "profit":money.fmt(row.profit_amount) if known else None}
            if source_links:
                item["id"] = row.pk
            for key in visible:
                item[key] = getattr(row.project_version, RESULT_HISTORY[key].split(".")[-1]) or None
            grouped[row.project_id].append(item)
        projects = []
        for project, sources in grouped.items():
            amount = None if any(s["profit"] is None for s in sources) else money.sum_money(s["profit"] for s in sources)
            projects.append({"project_id":project, "amount":amount, "months":sources, "rank":None})
        projects.sort(key=lambda item:(item["amount"] is None, -(item["amount"] or money.ZERO), item["project_id"]))
        previous = None
        rank = None
        for index, item in enumerate(projects, 1):
            amount = item.pop("amount")
            if amount is not None:
                if amount != previous:
                    rank = index
                item["rank"] = rank
                previous = amount
            item["profit"] = money.fmt(amount) if amount is not None else None
        if named_projects is not None:
            projects = [item for item in projects if item["project_id"] in named_projects]
        pending = sum(item["profit"] is None for item in projects)
        known_total = money.fmt(money.sum_money(item["profit"] for item in projects if item["profit"] is not None))
        pager = ProfitPagination()
        response = pager.get_paginated_response(pager.paginate_queryset(projects, request))
        response.data.update(filter_fields=visible, pending=pending, known_total=known_total,
                             total_profit=known_total if projects and not pending else None)
        record_read(actor=request.user, resource=self.resource_code, action="view")
        response["Cache-Control"] = "private, no-store"
        return response


urlpatterns = [path("month-results/ranking/", ProfitRanking.as_view())]
