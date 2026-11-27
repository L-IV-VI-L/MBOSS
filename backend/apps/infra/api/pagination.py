"""控制面统一分页；拒绝未知查询，防止以后悄悄开放敏感过滤或排序。"""

from contextlib import contextmanager

from django.db import connection, transaction
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination


@contextmanager
def report_snapshot():
    """让同次报表的记录、授权和跨页汇总采用一致的数据库快照。"""
    if connection.vendor == "mysql" and connection.get_autocommit():
        # 隔离级别只应用到下一个事务，查询完毕后连接恢复原配置。
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    with transaction.atomic():
        yield


def validate_query(request, allowed=()):
    """只接受显式列出的单值参数；重复参数不由各框架自行选首项或末项。"""
    query = request.query_params
    if set(query) - set(allowed) or any(len(query.getlist(key)) != 1 for key in query):
        raise ValidationError()


class APIPagination(PageNumberPagination):
    """默认每页 50 条、上限 100；非法大小直接拒绝，不隐式截断或放大范围。"""

    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 100
    last_page_strings = ()
    # 子类可扩展已声明的筛选参数；原管理列表仍只接受分页参数。
    allowed_query_params = ("page", "page_size")

    def paginate_queryset(self, queryset, request, view=None):
        validate_query(request, self.allowed_query_params)
        for key in ("page", "page_size"):
            value = request.query_params.get(key)
            if value is not None and (not value.isascii() or not value.isdigit() or len(value) > 9 or int(value) < 1):
                raise ValidationError()
        if int(request.query_params.get("page_size", self.page_size)) > self.max_page_size:
            raise ValidationError()
        return super().paginate_queryset(queryset, request, view)


def paginated_response(queryset, request, serializer):
    """调用方必须先完成控制面检查或业务范围过滤，并提供稳定排序和输出白名单。"""
    pagination = APIPagination()
    page = pagination.paginate_queryset(queryset, request)
    return pagination.get_paginated_response(serializer(page, many=True).data)
