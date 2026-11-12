"""字典维护与只读审计 HTTP 适配；实际权限和业务规则由服务执行。"""

from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.api.serializers import AuditQuery, DictionaryCreate, DictionaryUpdate
from apps.infra.services import audit_query, dictionaries
from apps.rbac.api.base import AuthorizationAPIView, ManagementAPIView
from apps.rbac.services.policy import PolicyDenied, for_user


class DictionariesView(ManagementAPIView):
    """父子列表均独立鉴权，创建成功不隐含读取新对象。"""
    paginated = True

    def get(self, request, dictionary_id=None):
        pagination = APIPagination()
        page = pagination.paginate_queryset(dictionaries.rows(actor=request.user, parent_id=dictionary_id), request)
        response = pagination.get_paginated_response([
            dictionaries.output(actor=request.user, row=row, parent_id=dictionary_id) for row in page
        ])
        response.data["create_fields"] = dictionaries.create_fields(actor=request.user, parent_id=dictionary_id)
        return response

    def post(self, request, dictionary_id=None):
        data = DictionaryCreate(data=request.data)
        data.is_valid(raise_exception=True)
        dictionaries.save(actor=request.user, values=dict(data.validated_data), parent_id=dictionary_id)
        return Response(status=204)


class DictionaryView(ManagementAPIView):
    """详情不存在与越权同为拒绝；不提供删除。"""

    def get(self, request, pk, dictionary_id=None):
        row = dictionaries.rows(actor=request.user, parent_id=dictionary_id).filter(pk=pk).first()
        if row is None:
            raise PolicyDenied()
        return Response(dictionaries.output(actor=request.user, row=row, parent_id=dictionary_id))

    def patch(self, request, pk, dictionary_id=None):
        data = DictionaryUpdate(data=request.data)
        data.is_valid(raise_exception=True)
        dictionaries.save(actor=request.user, values=dict(data.validated_data), parent_id=dictionary_id, pk=pk)
        return Response(status=204)


class AuditPagination(APIPagination):
    """额外参数只在审计入口开放，字段许可由查询服务核对。"""
    allowed_query_params = ("page", "page_size", "action", "resource_code", "start", "end")


class AuditView(AuthorizationAPIView):
    """只读列表/详情；先准备安全结果，审计访问成功后才发送。"""

    def get(self, request, pk=None):
        for_user(request.user).current_user()
        validate_query(request, AuditPagination.allowed_query_params if pk is None else ())
        query = AuditQuery(data={key: value for key, value in request.query_params.items() if key not in ("page", "page_size")})
        query.is_valid(raise_exception=True)
        rows = audit_query.rows(actor=request.user, filters=query.validated_data)
        if pk is None:
            pagination = AuditPagination()
            page = pagination.paginate_queryset(rows, request)
            response = pagination.get_paginated_response([audit_query.output(actor=request.user, row=row) for row in page])
            response.data["query_fields"] = audit_query.query_fields(actor=request.user)
        else:
            row = rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            response = Response(audit_query.output(actor=request.user, row=row))
        audit_query.record_access(actor=request.user, pk=pk)
        return response
