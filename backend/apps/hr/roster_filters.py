"""正式花名册查询。过滤条件和候选目录均按当前账号的对象及明文字段范围计算。"""
from datetime import date
import re

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.org.models import Department
from apps.pm.models import Project
from .roster_projects import visible_members, require_project_fields
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .models import Position
from .services.roster_search import dated_project_membership

RESOURCE = "hr.employee"
QUERY_KEYS = ("search", "department_id", "position_id", "project_id", "grade_min", "grade_max", "hired_from", "hired_to")
CATALOGS = {"department_id": ("hr.department", Department), "position_id": ("hr.position", Position),
            "project_id": ("pm.project", Project)}


def readable(policy, resource, *fields):
    """隐藏或部分脱敏字段不能用于反推人数。"""
    try:
        policy.require_query_fields(resource, "view", fields)
        return True
    except PolicyDenied:
        return False


def search_fields(policy):
    return [lookup for field, lookup in (("full_name", "employment__employee__full_name"), ("employee_no", "employment__employee_no"))
            if readable(policy, RESOURCE, field)]


def require_catalog_filter(policy, key):
    resource, _ = CATALOGS[key]
    policy.require_query_fields(RESOURCE, "view", ("employee_id" if key == "project_id" else key,))
    policy.require_query_fields(resource, "view", ("id", "name"))
    if key == "project_id":
        require_project_fields(policy)


class RosterFilterOptions(ResourceAPIView):
    """列表筛选直接使用获准的部门、岗位及项目名称，保留历史停用项。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request):
        validate_query(request)
        policy = self.policy
        result = {"search": bool(search_fields(policy)), "grade": readable(policy, RESOURCE, "position_grade_level"),
                  "hired": readable(policy, RESOURCE, "hired_on"), "left": readable(policy, RESOURCE, "left_on")}
        for key in CATALOGS:
            try:
                require_catalog_filter(policy, key)
            except PolicyDenied:
                continue
            result[key] = True
        return Response(result)


class RosterCatalogOptions(ResourceAPIView):
    """按稳定顺序分页读取已授权目录，停用岗位仍可用于查找离职员工。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, kind):
        if kind not in CATALOGS:
            raise ValidationError("请选择部门、岗位或项目。")
        require_catalog_filter(self.policy, kind)
        resource, model = CATALOGS[kind]
        rows = self.policy.scope(resource, "view").filter(model.objects.all())
        pagination = APIPagination()
        page = pagination.paginate_queryset(rows.order_by("name", "pk").values("id", "name"), request)
        return pagination.get_paginated_response(page)


def integer(text, *, identifier=False):
    if not re.fullmatch(r"-?[0-9]{1,19}", text):
        raise ValidationError("编号或岗级须为整数。")
    value = int(text)
    if not ((0 < value < 2**63) if identifier else (-2**31 <= value < 2**31)):
        raise ValidationError("编号或岗级超出范围。")
    return value


def business_date(text):
    try:
        value = date.fromisoformat(text)
        if value.isoformat() == text:
            return value
    except ValueError:
        pass
    raise ValidationError("入职日期格式应为 YYYY-MM-DD。")


def filter_roster(rows, params, state, policy):
    """在分页前取各条件交集，离职记录使用最后在职日匹配项目。"""
    term = params.get("search", "").strip()
    if term:
        if len(term) > 128:
            raise ValidationError("姓名或工号最多 128 个字符。")
        lookups = search_fields(policy)
        if not lookups:
            raise PolicyDenied("field")
        predicate = Q()
        for lookup in lookups:
            predicate |= Q(**{lookup + "__icontains": term})
        rows = rows.filter(predicate)
    for lower, upper, field, path, parser in (
        ("grade_min", "grade_max", "position_grade_level", "position_grade_level", integer),
        ("hired_from", "hired_to", "hired_on", "employment__hired_on", business_date),
    ):
        if lower not in params and upper not in params:
            continue
        policy.require_query_fields(RESOURCE, "view", (field,))
        first = parser(params[lower]) if lower in params else None
        last = parser(params[upper]) if upper in params else None
        if first is not None and last is not None and first > last:
            raise ValidationError("范围起点不能晚于或大于终点。")
        if first is not None:
            rows = rows.filter(**{path+"__gte":first})
        if last is not None:
            rows = rows.filter(**{path+"__lte":last})
    for key, (resource, model) in CATALOGS.items():
        if key not in params:
            continue
        require_catalog_filter(policy, key)
        selected = related(policy, resource, model.objects.all(), pk=integer(params[key], identifier=True))
        if key != "project_id":
            rows = rows.filter(**{key:selected.pk})
            continue
        day = OuterRef("employment__left_on") if state == "left" else timezone.localdate()
        members = dated_project_membership(selected.pk, day, employee_key="employment__employee_id")
        rows = rows.filter(Exists(visible_members(policy, members)))
    return rows
