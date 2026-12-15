"""可追溯的绩效调整台账，候选只展示当前账号可办理的业务月确认结果。"""

from django.core.exceptions import ValidationError
from django.urls import path

from apps.infra.api.pagination import APIPagination, validate_query
from apps.pm.workbench_params import request_key
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, positive_id
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .manual_adjustment_declaration import INPUTS, RESOURCE
from .models import RecordStatus
from .monthly_roi_api import month_value
from .roster_filters import readable
from .services import manual_adjustments as service
from .services.payroll import confirm_payroll_adjustment, void_manual_adjustment
from .services.performance_results import get_performance_item_amounts


COMMANDS = {"confirm": ((), ()), "void_draft": (("reason",), ())}
LIST_FILTERS = ("business_month", "period_month", "employee_name", "status_code")


class AdjustmentPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, *LIST_FILTERS)


class ResultPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "business_month")


class ResultChoices(ResourceAPIView):
    resource_code, action_map = RESOURCE, {"get": "create"}

    def get(self, request):
        validate_query(request, ResultPagination.allowed_query_params)
        month = month_value(request.query_params.get("business_month"))
        results = list(service.current_results().filter(period_month=month).order_by("employee__full_name", "pk"))
        departments = service.candidate_departments(results, month)
        choices = []
        for result in results:
            try:
                row = service.result_candidate(self.policy, result, departments[result.employment_id])
            except PolicyDenied:
                continue
            choices.append((row, result))
        pagination = ResultPagination()
        items = []
        for row, result in pagination.paginate_queryset(choices, request):
            # 候选在分页前按目标部门裁剪，金额仅为返回的当前页解密。
            values = {"id": result.pk, "result_id": result.pk, "employee_name": result.employee.full_name,
                      "business_month": result.period_month, "result_kind": result.get_category_code_display(),
                      "result_version": result.revision_no, "original_amount": True}
            items.append(self.policy.project(RESOURCE, "view", row, values, plain_loaders={
                "original_amount": lambda _, item=result: get_performance_item_amounts(item).net_amount,
            }))
        return pagination.get_paginated_response(items)


class Adjustments(BusinessListView):
    resource_code = RESOURCE
    required_fields = writable_fields = INPUTS
    ordering = ("-pk",)
    pagination_class = AdjustmentPagination

    def get(self, request):
        response = super().get(request)
        response.data["filter_fields"] = [key for key in LIST_FILTERS if readable(self.policy, RESOURCE, key)]
        response["Cache-Control"] = "private, no-store"
        return response

    def queryset(self):
        rows = service.adjustment_rows()
        params = self.request.query_params
        for key in LIST_FILTERS:
            if key in params:
                self.policy.require_query_fields(RESOURCE, "view", (key,))
        if "business_month" in params:
            rows = rows.filter(manual_result__period_month=month_value(params["business_month"]))
        if "period_month" in params:
            # 草稿的数据库月份仅是登记占位。复核才确定发放月，与台账实际展示的月份一致。
            rows = rows.filter(confirmed_at__isnull=False, period_month=month_value(params["period_month"]))
        if "employee_name" in params:
            name = params["employee_name"].strip()
            if not name or len(name) > 128:
                raise ValidationError("员工姓名须为 1 至 128 个字符。")
            rows = rows.filter(manual_result__employee__full_name__icontains=name)
        if "status_code" in params:
            if params["status_code"] not in (RecordStatus.DRAFT, RecordStatus.CONFIRMED, RecordStatus.VOID):
                raise ValidationError("请选择待确认、已确认或已撤销。")
            rows = rows.filter(status_code=params["status_code"])
        return rows

    def present(self, row):
        data = service.project_adjustment(self.policy, row)
        eligible = data.get("status_code") == RecordStatus.DRAFT
        if eligible:
            try:
                service.require_review_fields(self.policy, row)
            except PolicyDenied:
                eligible = False
        # 登记人不能确认自己的调整，但可在单独获得撤销权限后纠正误建。
        data.update(command_projection(self.policy, RESOURCE, row, COMMANDS, available=lambda action:
            eligible and (action == "void_draft" or row.created_by_id != self.policy.current_user().pk)))
        return data

    def create(self, context, data):
        return service.register_adjustment(policy=context, result_id=positive_id(data["result_id"]), amount=data["amount"],
                                           reason=data["reason"], request_key=request_key(self.request, RESOURCE))


class Approve(RowCommand):
    resource_code, action, action_map, specs = RESOURCE, "confirm", {"post": "confirm"}, COMMANDS
    lock_row_first = False

    def get_queryset(self):
        return service.adjustment_rows()

    def apply(self, context, row, data):
        return confirm_payroll_adjustment(row.pk, actor_id=context.current_user().pk)


class VoidAdjustment(Approve):
    """手工绩效调整与工资奖扣共用状态及引用保护。"""
    action, action_map = "void_draft", {"post": "void_draft"}

    def apply(self, context, row, data):
        void_manual_adjustment(row, policy=context, reason=data["reason"])


urlpatterns = [
    path("performance-adjustments/", Adjustments.as_view()),
    path("performance-adjustments/results/", ResultChoices.as_view()),
    path("performance-adjustments/<int:pk>/confirm/", Approve.as_view()),
    path("performance-adjustments/<int:pk>/void_draft/", VoidAdjustment.as_view()),
]
