"""正式花名册查询。过滤条件和候选目录均按当前账号的对象及明文字段范围计算。"""
from datetime import date
import re

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.org.models import Department
from apps.pm.models import Project
from .roster_projects import visible_members, require_project_fields
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import projected_list, related
from apps.rbac.services.policy import PolicyDenied
from .models import EmployeePrivate, Position
from .services.identity_demographics import read_demographics, with_verified_revision
from .workbench_actions import roster_rows
from .services.roster_search import dated_project_membership
from .services.employee_numbers import is_generated_number

RESOURCE = "hr.employee"
QUERY_KEYS = ("search", "department_id", "position_id", "position_name", "project_id", "grade_min", "grade_max", "hired_from", "hired_to",
              "age_min", "age_max", "sex")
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

    @projected_list
    def get(self, request):
        validate_query(request)
        policy = self.policy
        result = {"search": bool(search_fields(policy)), "grade": readable(policy, RESOURCE, "position_grade_level"),
                  "hired": readable(policy, RESOURCE, "hired_on"), "left": readable(policy, RESOURCE, "left_on")}
        result["position_name"] = readable(policy, RESOURCE, "position_name")
        result.update(age=readable(policy, RESOURCE, "age"), sex=readable(policy, RESOURCE, "sex"))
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

    @projected_list
    def get(self, request, kind):
        if kind not in CATALOGS:
            raise ValidationError("请选择部门、岗位或项目。")
        require_catalog_filter(self.policy, kind)
        resource, model = CATALOGS[kind]
        rows = self.policy.scope(resource, "view").filter(model.objects.all())
        pagination = APIPagination()
        page = pagination.paginate_queryset(rows.order_by("name", "pk").values("id", "name"), request)
        return pagination.get_paginated_response(page)


def roster_state_rows(policy, state):
    if state != "current":
        policy.require_query_fields(RESOURCE, "view", ("hired_on" if state == "pending" else "left_on",))
    return roster_rows(state)


def selected_catalog_entry(policy, key, value):
    require_catalog_filter(policy, key)
    resource, model = CATALOGS[key]
    return related(policy, resource, model.objects.all(), pk=integer(value, identifier=True))


def assignment_position_names(rows):
    """在调用方已限定的任职范围内返回去重岗位名称。"""
    return (rows.exclude(position_name__isnull=True).exclude(position_name="").order_by("position_name")
            .values_list("position_name", flat=True).distinct())


class PositionNamePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "employment_state", "department_id")


class RosterPositionNames(ResourceAPIView):
    """从可读任职段取岗位名称，兼容没有目录编号的早期档案。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        pagination = PositionNamePagination()
        validate_query(request, pagination.allowed_query_params)
        self.policy.require_query_fields(RESOURCE, "view", ("position_name",))
        params = request.query_params
        rows = roster_state_rows(self.policy, params.get("employment_state", "current"))
        rows = self.policy.scope(RESOURCE, "view").filter(rows)
        if "department_id" in params:
            department = selected_catalog_entry(self.policy, "department_id", params["department_id"])
            rows = rows.filter(department_id=department.pk)
        page = pagination.paginate_queryset(assignment_position_names(rows), request)
        response = pagination.get_paginated_response(page)
        response["Cache-Control"] = "private, no-store"
        return response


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


def filter_demographics(rows, params, policy):
    """先取两个任用均获准且满足其余条件的员工，再分批读取证件派生资料或已核验的资料。"""
    minimum = params.get("age_min")
    maximum = params.get("age_max")
    sex = params.get("sex")
    if minimum is None and maximum is None and sex is None:
        return rows
    if minimum is not None or maximum is not None:
        policy.require_query_fields(RESOURCE, "view", ("age",))
        minimum = integer(minimum) if minimum is not None else 0
        maximum = integer(maximum) if maximum is not None else 9999
        if not 0 <= minimum <= maximum <= 9999:
            raise ValidationError("年龄区间须为非负周岁，起点不能超过终点。")
    if sex is not None:
        policy.require_query_fields(RESOURCE, "view", ("sex",))
        if sex not in ("M", "F"):
            raise ValidationError("请选择可查询的性别。")

    scope = policy.scope(RESOURCE, "view")
    eligible = scope.filter(rows).order_by().values("employment__employee_id")
    latest = scope.filter(roster_rows("current") | roster_rows("left") | roster_rows("pending")).filter(
        employment_id=F("employment__employee__latest_employment_id")
    ).order_by().values("employment__employee_id")
    records = with_verified_revision(EmployeePrivate.objects.filter(employee_id__in=eligible).filter(employee_id__in=latest))
    records = records.filter(Q(identity_type_code="CN_ID") | Q(demo_revision_no__isnull=False))
    records = records.only("employee_id", "identity_type_code", "identity_ciphertext", "encryption_key_version")
    record_read(actor=policy.current_user(), resource=RESOURCE, action="roster.demographics.filter")
    matched = []
    today = timezone.localdate()
    for private in records.iterator(chunk_size=256):
        derived = read_demographics(private, today)
        if derived is None or (sex is not None and derived["sex"] != sex):
            continue
        if minimum is not None and (derived["age"] is None or not minimum <= derived["age"] <= maximum):
            continue
        matched.append(private.employee_id)
    return rows.filter(employment__employee_id__in=matched)


def filter_inclusive_range(rows, params, lower, upper, path, parser):
    """对已经授权的花名册字段或工资快照执行含两端的范围查询。"""
    first = parser(params[lower]) if lower in params else None
    last = parser(params[upper]) if upper in params else None
    if first is not None and last is not None and first > last:
        raise ValidationError("范围起点不能晚于或大于终点。")
    if first is not None:
        rows = rows.filter(**{path+"__gte":first})
    if last is not None:
        rows = rows.filter(**{path+"__lte":last})
    return rows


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
            exact = lookup == "employment__employee_no" and is_generated_number(term)
            predicate |= Q(**{lookup + ("__iexact" if exact else "__icontains"): term})
        rows = rows.filter(predicate)
    for lower, upper, field, path, parser in (
        ("grade_min", "grade_max", "position_grade_level", "position_grade_level", integer),
        ("hired_from", "hired_to", "hired_on", "employment__hired_on", business_date),
    ):
        if lower not in params and upper not in params:
            continue
        policy.require_query_fields(RESOURCE, "view", (field,))
        rows = filter_inclusive_range(rows, params, lower, upper, path, parser)
    if "position_name" in params:
        policy.require_query_fields(RESOURCE, "view", ("position_name",))
        name = params["position_name"]
        if "position_id" in params or not name.strip() or len(name) > 64:
            raise ValidationError("请选择一个任职岗位名称（最多 64 个字符）或一个目录岗位。")
        rows = rows.filter(position_name=name)
    for key in CATALOGS:
        if key not in params:
            continue
        selected = selected_catalog_entry(policy, key, params[key])
        if key != "project_id":
            rows = rows.filter(**{key:selected.pk})
            continue
        day = {"left": OuterRef("employment__left_on"), "pending": OuterRef("employment__hired_on")}.get(state, timezone.localdate())
        members = dated_project_membership(selected.pk, day, employee_key="employment__employee_id")
        rows = rows.filter(Exists(visible_members(policy, members)))
    return filter_demographics(rows, params, policy)
