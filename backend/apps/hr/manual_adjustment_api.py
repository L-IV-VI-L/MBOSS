"""可追溯的绩效调整台账，候选只展示当前账号可办理的业务月确认结果。"""
from functools import lru_cache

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
from .services import manual_adjustments as service
from .services.payroll import _open, confirm_payroll_adjustment
from .services.performance_results import get_performance_item_amounts


COMMANDS = {"confirm": ((), ())}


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

    def queryset(self):
        return service.adjustment_rows()

    def present(self, row):
        result = row.manual_result
        values = {"id": row.pk, "result_id": result.pk, "business_month": result.period_month,
                  "result_version": result.revision_no, "result_kind": result.get_category_code_display(),
                  "employee_name": result.employee.full_name, "original_amount": True, "amount": True,
                  "reason": row.reason, "period_month": row.period_month if row.confirmed_at else None,
                  "submitted_by": row.created_by.get_username(), "approved_by": row.confirmed_by.get_username() if row.confirmed_by else None,
                  "confirmed_at": row.confirmed_at, "status_code": row.status_code, "original_payroll_id": row.original_payroll_record_id}
        amounts = lru_cache(maxsize=1)(_open)
        data = self.policy.project(RESOURCE, "view", row, values, plain_loaders={
            "original_amount": lambda r: amounts(r)["original_amount"], "amount": lambda r: amounts(r)["amount"]})
        eligible = row.status_code == RecordStatus.DRAFT and row.created_by_id != self.policy.current_user().pk
        if eligible:
            try:
                service.require_review_fields(self.policy, row)
            except PolicyDenied:
                eligible = False
        data.update(command_projection(self.policy, RESOURCE, row, COMMANDS, available=lambda _: eligible))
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


urlpatterns = [
    path("performance-adjustments/", Adjustments.as_view()),
    path("performance-adjustments/results/", ResultChoices.as_view()),
    path("performance-adjustments/<int:pk>/confirm/", Approve.as_view()),
]
