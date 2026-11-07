"""仅测试进程挂载的资源路由，正式 ROOT_URLCONF 不导入本文件。"""

from django.urls import include, path
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import build_catalog
from apps.rbac.services.operations import UpdateItem, update_many
from apps.rbac.tests.policy_resources import DECLARATIONS, TestRecord
from kit.money import d


def values(record):
    return {key: getattr(record, key) for key in ("id", "label", "project_id", "department_id", "owner_user_id", "amount", "tax", "status")}


def validate(record, changes):
    """测试校验器只做类型转换，归属双重范围由统一服务执行。"""
    return {key: d(value) if key in {"amount", "tax"} else value for key, value in changes.items()}


def state_guard(record, changes):
    return record.status != "closed"


def apply(record, changes):
    for key, value in changes.items():
        setattr(record, key, value)
    record.save()


class RecordsView(ResourceAPIView):
    """演示先范围后查询/分页，再逐记录投影；没有自己的授权算法。"""

    resource_code = "fixture.record"
    action_map = {"get": "view", "patch": "update"}

    def get_catalog(self):
        return build_catalog(DECLARATIONS)

    def get(self, request, pk=None):
        scope = self.policy.scope(self.resource_code, self.action)
        if pk is not None:
            record = scope.get(TestRecord.objects.all(), pk)
            return Response(self.policy.project(self.resource_code, self.action, record, values(record)))
        if set(request.query_params) - {"page", "project", "ordering", "q"}:
            raise ValidationError("不支持的查询条件。")
        records = scope.filter(TestRecord.objects.all())
        if "project" in request.query_params:
            self.policy.require_query_fields(self.resource_code, self.action, {"project_id"})
            records = records.filter(project_id=int(request.query_params["project"]))
        if "ordering" in request.query_params:
            ordering = request.query_params["ordering"]
            self.policy.require_query_fields(self.resource_code, self.action, {ordering.lstrip("-")})
            records = records.order_by(ordering, "pk")
        if "q" in request.query_params:
            self.policy.require_query_fields(self.resource_code, self.action, {"label"})
            records = records.filter(label__icontains=request.query_params["q"])
        pagination = PageNumberPagination()
        pagination.page_size = 2
        page = pagination.paginate_queryset(records, request)
        return pagination.get_paginated_response([self.policy.project(self.resource_code, self.action, record, values(record)) for record in page])

    def patch(self, request, pk):
        count = update_many(actor=request.user, catalog=self.policy.catalog, resource=self.resource_code, action=self.action,
                            queryset=TestRecord.objects.all(), items=(UpdateItem(pk, request.data),),
                            validate=validate, state_guard=state_guard, apply=apply)
        return Response({"updated": count})


class BatchView(RecordsView):
    action_map = {"post": "update"}

    def post(self, request):
        if not isinstance(request.data, list):
            raise ValidationError("批量请求必须为列表。")
        items = tuple(UpdateItem(item["id"], item["values"]) for item in request.data)
        count = update_many(actor=request.user, catalog=self.policy.catalog, resource=self.resource_code, action=self.action,
                            queryset=TestRecord.objects.all(), items=items, validate=validate, state_guard=state_guard, apply=apply)
        return Response({"updated": count})


class ExportView(RecordsView):
    """只测试 export 的裁剪，不生成或公开真实文件。"""

    action_map = {"get": "export"}


class DownloadView(RecordsView):
    """只测试 download 独立授权，文件元数据和存储留待 BASE-10。"""

    action_map = {"get": "download"}


urlpatterns = [
    path("api/core/", include("apps.core.api.urls")), path("api/rbac/", include("apps.rbac.api.urls")),
    path("fixture/records/", RecordsView.as_view()), path("fixture/records/<int:pk>/", RecordsView.as_view()),
    path("fixture/batch/", BatchView.as_view()), path("fixture/export/", ExportView.as_view()),
    path("fixture/download/", DownloadView.as_view()),
]
