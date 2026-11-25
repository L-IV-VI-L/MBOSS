"""按工资快照和该笔工资采用的 HR 任职查询有效实发。"""
from datetime import date
import re

from django.core.exceptions import ValidationError
from apps.infra.api.pagination import APIPagination
from apps.rbac.services.policy import PolicyDenied
from .models import Assignment
from .roster_filters import filter_inclusive_range, filter_roster, integer, readable

PAY = "hr.payroll"
HR = "hr.employee"
SNAPSHOTS = {"employee_name": "employee_name_snapshot", "employee_no": "employee_no_snapshot",
             "department_name": "department_name_snapshot"}
JOB_FIELDS = {"position_name": ("position_name",), "position_grade_level": ("grade_min", "grade_max"),
              "hired_on": ("hired_from", "hired_to"), "sex": ("sex",)}
JOB_KEYS = tuple(key for keys in JOB_FIELDS.values() for key in keys)


class PayrollPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "end_month", *SNAPSHOTS, *JOB_KEYS)


def query_fields(policy):
    """可用条件独立于本页是否有记录；涉及人事字段时同时核对两端员工标识读取权。"""
    keys = {field for field in SNAPSHOTS if readable(policy, PAY, field)}
    if readable(policy, PAY, "period_month"):
        keys.update(("period_month", "end_month"))
    if "employee_no" in keys and readable(policy, HR, "employee_id"):
        for field, params in JOB_FIELDS.items():
            if readable(policy, HR, field):
                keys.update(params)
    return keys


def _month(value):
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        raise ValidationError("请选择有效的工资所属月。")
    try:
        return date.fromisoformat(value + "-01")
    except ValueError as exc:
        raise ValidationError("请选择有效的工资所属月。") from exc


def _text(value):
    value = value.strip()
    if not 1 <= len(value) <= 128:
        raise ValidationError("查询文字须为 1 至 128 个字符。")
    return value


def filter_payroll(rows, params, policy, allowed):
    """先按可见工资版本及快照缩小范围，再在采用的任职段上取交集，最后分页。"""
    fields = set(params) - set(APIPagination.allowed_query_params)
    if fields - allowed:
        raise PolicyDenied("field")
    if "end_month" in fields and "period_month" not in fields:
        raise ValidationError("请先选择开始月份。")
    if "period_month" in fields:
        start = _month(params["period_month"])
        end = _month(params["end_month"]) if "end_month" in fields else start
        if end < start:
            raise ValidationError("结束月份不能早于开始月份。")
        rows = rows.filter(batch__period_month__range=(start, end))
    for field, snapshot in SNAPSHOTS.items():
        if field in fields:
            rows = rows.filter(**{snapshot + "__icontains": _text(params[field])})
    if fields.intersection(JOB_KEYS):
        rows = filter_inclusive_range(rows, params, "grade_min", "grade_max", "position_grade_level_snapshot", integer)
        jobs = policy.scope(HR, "view").filter(Assignment.objects.filter(pk__in=rows.order_by().values("assignment_id")))
        if "position_name" in fields:
            jobs = jobs.filter(position_name__icontains=_text(params["position_name"]))
        # 入职日期和性别沿用相应任用，岗级已按确认时快照筛选，仍要求可见该任职。
        criteria = {key: params[key] for key in ("hired_from", "hired_to", "sex") if key in fields}
        matched = filter_roster(jobs, criteria, None, policy)
        rows = rows.filter(assignment_id__in=matched.order_by().values("pk"))
    return rows
