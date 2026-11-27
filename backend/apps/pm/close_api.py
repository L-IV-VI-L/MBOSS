"""按历史项目部门核对项目月结，生成时锁定项目并复读用户已核准的来源。"""
from datetime import date
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.business import BusinessListView, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .close_declaration import CLOSE_OPTIONAL, CLOSE_REQUIRED
from .models import ProjectVersion
from .close_source_detail import urlpatterns as source_detail_urls
from .services.close_review import ClosingSources, month_versions
from .services.operations import _project_lock


SPECS = {"close_month":(CLOSE_REQUIRED, CLOSE_OPTIONAL)}
EVIDENCE = ("period_month", "income_basis", "labor_basis", "expense_basis", "source_digest", "source_issue")


def period(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        month = date.fromisoformat(value + "-01" if len(value) == 7 else value)
        if month.day != 1 or month.year == 9999:
            raise ValueError
        return month
    except ValueError:
        raise ValidationError("请选择有效的归属月份。")


class ClosePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month")


class CloseReviews(BusinessListView):
    resource_code = "pm.close_review"
    pagination_class = ClosePagination

    def queryset(self):
        value = self.request.query_params.get("period_month")
        if value is not None:
            self.policy.require_query_fields(self.resource_code, "view", ("period_month",))
        self.month = period(value) if value is not None else timezone.localdate().replace(day=1)
        return month_versions(self.month)

    def present(self, row, *, detail=False):
        sources = ClosingSources(row, self.month)
        result = self.policy.project(self.resource_code, "view", row, sources.summary())
        states = self.policy.read_fields(self.resource_code, "view", row)
        commands = command_projection(self.policy, self.resource_code, row, SPECS,
            available=lambda _: not sources.issues and all(states[k] == "PLAIN" for k in EVIDENCE))
        if detail and states.get("expense_basis") == "PLAIN":
            result["expense_lines"] = sources.expense_lines(states)
            if sources.finance:
                result["monthly_costs"] = {key: format(value, ".2f") for key, value in (
                    ("base_cost", sources.finance.base_cost), ("sales_expense", sources.finance.sales_expense))
                    if value is not None}
        return {**result, **commands}


class CloseReviewDetail(CloseReviews):
    """表单只读取指定业务月有效且可见的项目版本，同时返回当前可用动作。"""
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, ("period_month",))
        if "period_month" not in request.query_params:
            raise ValidationError("请指定核对月份。")
        version = related(self.policy, self.resource_code, self.queryset(), pk=pk)
        result = self.present(version, detail=True)
        record_read(actor=request.user, resource=self.resource_code, action="view", target=pk)
        return Response(result, headers={"Cache-Control": "private, no-store"})


class CloseCommand(RowCommand):
    resource_code = "pm.close_review"
    specs = SPECS

    def get_queryset(self):
        return ProjectVersion.objects.all()

    def apply(self, context, row, data):
        states = context.read_fields(self.resource_code, "view", row)
        if any(states[k] != "PLAIN" for k in EVIDENCE):
            raise PolicyDenied("field")
        _project_lock(row.project_id)
        month = period(data["period_month"])
        if not month_versions(month).filter(pk=row.pk).exists():
            raise ValidationError("该月最新项目版本已变化，请刷新后重新核对。")
        return ClosingSources(row, month).close(data,context.current_user().pk)


urlpatterns = [path("close-reviews/", CloseReviews.as_view()),
               path("close-reviews/<int:pk>/", CloseReviewDetail.as_view()),
               path("close-reviews/<int:pk>/close_month/", CloseCommand.as_view(action_map={"post":"close_month"}))] + source_detail_urls
