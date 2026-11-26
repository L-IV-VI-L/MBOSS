"""按已确认月报的历史项目名称、部门和业务月份筛选经营指标。"""
import re
from contextlib import contextmanager
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from apps.infra.api.pagination import APIPagination
from apps.rbac.services.policy import PolicyDenied
from .close_api import period


METRIC = "pm.month_metric"
FILTER_FIELDS = {"period_month": "period_month", "end_month": "period_month", "project_name": "project_name",
                 "department_name": "department_name"}


class MetricPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, *FILTER_FIELDS)


@contextmanager
def metric_read_snapshot():
    """列表、历史部门范围、金额合计和实播来源在同一次请求中读取一致的月报版本。"""
    if connection.vendor == "mysql" and connection.get_autocommit():
        # SET TRANSACTION 只设置下一个事务。请求完成后，连接继续使用平台原有隔离级别。
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    with transaction.atomic():
        yield


def metric_filters(policy):
    """只有在整个可查询范围能读相应明文时，才允许按该字段筛选。"""
    available = set()
    for field in set(FILTER_FIELDS.values()):
        try:
            policy.require_query_fields(METRIC, "view", (field,))
        except PolicyDenied:
            continue
        available.add(field)
    return sorted(key for key, field in FILTER_FIELDS.items() if field in available)


def filter_metrics(rows, query, permitted):
    """月份两端均包含；名称在所选业务月份对应的月报快照上匹配。"""
    if (FILTER_FIELDS.keys() & query.keys()) - set(permitted):
        raise PolicyDenied("field")
    months = {}
    for key in ("period_month", "end_month"):
        if key in query:
            value = query[key]
            if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
                raise ValidationError("请选择有效的经营月份。")
            months[key] = period(value)
    if "end_month" in months and ("period_month" not in months or months["end_month"] < months["period_month"]):
        raise ValidationError("请选择起始月份，结束月份须与起始月相同或在其之后。")
    if "period_month" in months:
        first = months["period_month"]
        rows = rows.filter(period_month__range=(first, months.get("end_month", first)))
    for key, path, limit in (("project_name", "project_version__project_name_snapshot__icontains", 128),
                             ("department_name", "project_version__department_name_snapshot__icontains", 64)):
        if key in query:
            value = query[key].strip()
            if not 1 <= len(value) <= limit:
                raise ValidationError("请填写有效的项目名称或部门名称。")
            rows = rows.filter(**{path: value})
    return rows
