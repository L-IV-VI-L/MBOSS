"""正式业务表单共用的分页、输出投影和受控新增入口。"""

from functools import wraps
from operator import attrgetter

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user


def projected_list(handler):
    """仅用于同步 GET 列表，读取数据与授权共用一个快照，写操作继续在控制锁内重新鉴权。"""
    @wraps(handler)
    def read(self, request, *args, **kwargs):
        if request.method != "GET":
            raise ValidationError("仅列表读取可以使用授权快照。")
        with report_snapshot(), self.policy.list_projection():
            return handler(self, request, *args, **kwargs)
    return read


def related(context, resource, queryset, **lookup):
    """服务端只在获准读取的对象范围里解析关联，未知与越界返回相同拒绝。"""
    record = context.scope(resource, "view").filter(queryset).filter(**lookup).first()
    if record is None:
        raise PolicyDenied()
    return record


def check_target(context, resource, department_id, data):
    """department_id 由调用方从已鉴权的父对象解析，全局资源传空。"""
    target = context.require_create(resource, {"ownership": Ownership(department_id=department_id)})
    context.require_write_fields(resource, "create", target, data.keys())


def positive_id(value):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ValidationError("关联编号无效。")
    return value


class BusinessListView(ResourceAPIView):
    """模块提供固定资源、标量字段和受控创建回调。每次写入在统一锁内重查。"""

    action_map = {"get": "view", "post": "create"}
    pagination_class = APIPagination
    ordering = ("pk",)
    read_fields = {}
    writable_fields = ()
    required_fields = ()

    def prepare_page(self, rows):
        """可一次查询本页来源状态，不能借此扩展已经通过部门筛选的记录。"""

    def present(self, row):
        values = {key: attrgetter(path)(row) for key, path in self.read_fields.items()}
        return self.policy.project(self.resource_code, "view", row, values)

    def created_headers(self, context, record):
        """允许模块返回可读新记录的位置，默认保持原有空响应。"""
        return {}

    def get(self, request):
        scope = self.policy.scope(self.resource_code, "view")
        pagination = self.pagination_class()
        rows = pagination.paginate_queryset(scope.filter(self.queryset()).order_by(*self.ordering), request)
        self.prepare_page(rows)
        result = pagination.get_paginated_response([self.present(row) for row in rows])
        if self.writable_fields:
            capabilities = self.policy.create_capabilities(self.resource_code, self.writable_fields)
        else:
            capabilities = {"can_create": False, "create_fields": []}
        result.data["capabilities"] = capabilities
        return result

    def post(self, request):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) - set(self.writable_fields) or set(self.required_fields) - set(data):
            raise ValidationError("表单字段无效。")
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(request.user)
            context.require_action(self.resource_code, "create")
            record = self.create(context, dict(data))
            record_change(actor=context.current_user(), resource=f"{self.resource_code}.action.create",
                          action="policy.write", target=record)
            headers = self.created_headers(context, record)
        return Response(status=204, headers=headers)
