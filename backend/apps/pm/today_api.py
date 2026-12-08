"""项目首页待办按照当前账号的业务身份及每种原始单据的范围与读权生成。"""
from django.core.exceptions import ValidationError
from django.urls import path
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import AuthorizationAPIView
from apps.rbac.services.policy import for_user
from .services.today_work import today_work


class TodayWork(AuthorizationAPIView):
    @report_snapshot()
    def get(self, request):
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "sources")
        validate_query(request, pager.allowed_query_params)
        sources = set(request.query_params.get("sources","exception,shift,target").split(","))
        if sources - {"exception","shift","target"}:
            raise ValidationError("请选择有效的来源。")
        policy = for_user(request.user)
        now, rows = today_work(policy, sources)
        page = pager.paginate_queryset(rows, request)
        response = pager.get_paginated_response(page)
        response.data["as_of"] = now
        if any(row["kind"] == "target" for row in page):
            for resource in ("pm.month_metric","pm.monthly_target"):
                record_read(actor=request.user, resource=resource, action="view")
        response["Cache-Control"] = "private, no-store"
        return response


urlpatterns = [path("today-work/", TodayWork.as_view())]
