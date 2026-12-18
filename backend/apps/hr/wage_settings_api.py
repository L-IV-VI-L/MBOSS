"""当前在职薪资设置。先圈定可查任职，再按原任职授权读取有效版本。"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import projected_list
from apps.rbac.services.policy import PolicyDenied
from kit.money import sum_money
from .models import Assignment, RecordStatus
from .payroll_input_models import WageStandard
from .roster_filters import assignment_position_names, filter_roster, readable, require_catalog_filter
from .services.payroll_inputs import effective_standard_ids_on, get_wage_standard_item_amount
from .wage_api import RESOURCE, readable_assignments
from .wage_declaration import SOCIAL_RESOURCE
from .workbench_actions import roster_rows


class SettingsPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "employee_name", "department_id",
                            "position_name", "position_match", "grade_min", "grade_max")


def page_standards(policy, page, on):
    ids = effective_standard_ids_on([row.employment for row in page], on)
    origins = readable_assignments(policy, Assignment.objects.filter(
        status_code=RecordStatus.CONFIRMED, employment__employee_id=OuterRef("employee_id"),
        valid_from__lte=OuterRef("valid_from"),
    )).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=OuterRef("valid_from")))
    versions = WageStandard.objects.filter(pk__in=set(ids.values()) - {None}).filter(Exists(origins))
    standards = {standard.pk: standard for standard in versions.prefetch_related("items")}
    return {job: standards[pk] for job, pk in ids.items() if pk in standards}


def can_select_catalog(policy, key):
    try:
        require_catalog_filter(policy, key)
    except PolicyDenied:
        return False
    return True


def settings_assignments(policy, params):
    rows = readable_assignments(policy, roster_rows("current"))
    # 只复用两页口径相同的条件。薪资设置按岗位关键词查询，花名册按所选全名匹配。
    shared = {key: params[key] for key in ("department_id", "grade_min", "grade_max") if key in params}
    return filter_roster(rows, shared, "current", policy)


class WagePositionPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "department_id")


class WagePositionNames(ResourceAPIView):
    """岗位建议只来自当前可查薪资的任职，含没有目录编号的早期档案。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        pagination = WagePositionPagination()
        validate_query(request, pagination.allowed_query_params)
        self.policy.require_query_fields("hr.employee", "view", ("position_name",))
        rows = settings_assignments(self.policy, request.query_params)
        page = pagination.paginate_queryset(assignment_position_names(rows), request)
        response = pagination.get_paginated_response(page)
        response["Cache-Control"] = "private, no-store"
        return response


class WageSettings(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        params = request.query_params
        validate_query(request, SettingsPagination.allowed_query_params)
        policy = self.policy
        rows = settings_assignments(policy, params)
        match = params.get("position_match", "contains")
        if match not in ("contains", "exact") or ("position_match" in params and "position_name" not in params):
            raise ValidationError("请选择岗位或输入岗位关键词。")
        position_lookup = "position_name" if match == "exact" else "position_name__icontains"
        for key, field, path in (("employee_name", "full_name", "employment__employee__full_name__icontains"),
                                 ("position_name", "position_name", position_lookup)):
            if key in params:
                policy.require_query_fields("hr.employee", "view", (field,))
                # 从建议点选时保留旧档案中的实际拼写；键入关键词沿用去除首尾空格的约定。
                term = params[key] if key == "position_name" and match == "exact" else params[key].strip()
                if not term.strip() or len(term) > 128:
                    raise ValidationError("请输入 1 至 128 个字符。")
                rows = rows.filter(**{path: term})

        on = timezone.localdate()
        pagination = SettingsPagination()
        page = pagination.paginate_queryset(rows.order_by("pk"), request)
        standards = page_standards(policy, page, on)
        # 列表只判断当前任职能否打开社保入口，选定账单月后由原接口逐段核验任职和办理权限。
        try:
            social_departments = set(policy.departments_with_access(
                SOCIAL_RESOURCE, "view", plain_fields=("bill",)
            ).filter(pk__in={row.department_id for row in page}).values_list("pk", flat=True))
        except PolicyDenied:
            social_departments = set()
        result = []
        for row in page:
            values = policy.project("hr.employee", "view", row, {
                "id": row.pk, "full_name": row.employment.employee.full_name,
                "employee_no": row.employment.employee_no, "department_id": row.department_id,
                "position_name": row.position_name, "position_grade_level": row.position_grade_level,
            })
            standard = standards.get(row.employment_id)
            values["can_view_social_bill"] = row.department_id in social_departments
            values["standard"] = None
            if standard:
                total = sum_money(get_wage_standard_item_amount(item) for item in standard.items.all())
                values["standard"] = {"version": standard.version_no, "start": standard.valid_from,
                                      "amount": format(total, ".2f")}
            result.append(values)
        response = pagination.get_paginated_response(result)
        response.data.update(as_of=on, filters={
            "employee_name": readable(policy, "hr.employee", "full_name"),
            "position_name": readable(policy, "hr.employee", "position_name"),
            "grade": readable(policy, "hr.employee", "position_grade_level"),
            "department_id": can_select_catalog(policy, "department_id"),
            "position_options": can_select_catalog(policy, "position_id"),
        })
        record_read(actor=request.user, resource=RESOURCE, action="view")
        response["Cache-Control"] = "private, no-store"
        return response
