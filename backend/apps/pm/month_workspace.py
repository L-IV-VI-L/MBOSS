"""按同一结算月合并业务岗位可查看的项目，来源、试算和确认仍使用原单接口。"""
from django.urls import path
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .close_api import period
from .models import MonthResult
from .services.close_review import month_versions
from .services.month_results import _latest_confirmed


REVIEW = "pm.close_review"
RESULT = "pm.month_result"


class MonthWorkspaceProjects(ResourceAPIView):
    """只枚举项目标识；用户选定品牌后才计算该项目的来源和金额。"""

    resource_code = REVIEW
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        validate_query(request, ("period_month",))
        month = period(request.query_params.get("period_month"))
        menus = {entry["code"] for entry in self.policy.menus()}
        projects = {}
        available = []
        for resource in (REVIEW, RESULT):
            if resource + ".menu.manage" not in menus:
                continue
            try:
                self.policy.require_query_fields(resource, "view", ("period_month",))
                scope = self.policy.scope(resource, "view")
            except PolicyDenied:
                continue
            available.append(resource)
            if resource == REVIEW:
                records = month_versions(month)
            else:
                records = _latest_confirmed(MonthResult, ("project_id", "period_month"), period_month=month)
            for row in scope.filter(records).select_related("project").order_by("pk"):
                fields = self.policy.read_fields(resource, "view", row)
                if fields.get("id") != "PLAIN":
                    continue
                record = projects.setdefault(row.project_id, {})
                if resource == REVIEW:
                    record["review"] = row.pk
                    if fields.get("project_name") == "PLAIN":
                        record["name"] = row.project_name_snapshot
                else:
                    record["result"] = row.pk
                    if fields.get("project_id") == "PLAIN":
                        record["project_id"] = row.project_id
                # 项目与月结版是两种标识。只有另获项目档案对应字段或结果项目字段读权才下发项目编号。
                if "project_id" not in record or "name" not in record:
                    try:
                        visible = self.policy.read_fields("pm.project", "view", row.project)
                    except PolicyDenied:
                        continue
                    if visible.get("id") == "PLAIN":
                        record["project_id"] = row.project_id
                    if visible.get("name") == "PLAIN":
                        record.setdefault("name", row.project.name)
        return Response({"projects": list(projects.values()), "available": available},
                        headers={"Cache-Control": "private, no-store"})


urlpatterns = [
    path("close-reviews/workspace-projects/", MonthWorkspaceProjects.as_view()),
    path("month-results/workspace-projects/", MonthWorkspaceProjects.as_view(resource_code=RESULT)),
]
