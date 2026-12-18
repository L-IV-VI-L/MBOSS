"""工作台填报项目月度目标，确认版本供经营及财务查询。"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Subquery
from django.urls import path
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .budget_declaration import AMOUNTS, CREATE, RESOURCE, REVISE
from .close_api import period
from .models import ConfirmationStatus, MonthlyTarget, Project
from .project_lifecycle_models import TargetBreakdown
from .services.project_lifecycle import CALENDAR_RULE, confirm_monthly_target, record_monthly_target
from .workbench_params import request_key


COMMANDS = {"confirm": ((), ()), "revise": (REVISE, ())}
REVIEW = {"project_id", "period_month", "revision_no", "status_code", "budget_rule", "daily_breakdown", *AMOUNTS}
DISPLAY = (*CREATE, "id", "revision_no", "status_code", "supersedes_id", "change_reason", "submitted_on", "confirmed_at")


def budgets():
    """同月最新登记可能仍是草稿。有效目标单独取最新的已确认版本。"""
    versions = MonthlyTarget.objects.filter(project_id=OuterRef("project_id"), period_month=OuterRef("period_month")).order_by("-revision_no")
    return MonthlyTarget.objects.select_related("project").annotate(
        latest_id=Subquery(versions.values("pk")[:1]),
        effective_id=Subquery(versions.filter(status_code=ConfirmationStatus.CONFIRMED).values("pk")[:1]),
        has_breakdowns=Exists(TargetBreakdown.objects.filter(monthly_target_id=OuterRef("pk"))),
    )


def calendar_budget(row):
    return row.original_budget_payload.get("calendar_rule") == CALENDAR_RULE


def budget_data(policy, row, fields):
    """读取目标版本和各指标值，拼接项目名称时核对来源字段。"""
    values = {field: getattr(row, field) for field in DISPLAY}
    rule = "有效自然日均分，尾差归最后一天" if calendar_budget(row) else ("历史分解" if row.has_breakdowns else "仅月度目标")
    values.update(is_effective=row.pk == row.effective_id, budget_rule=rule)
    try:
        names = policy.read_fields("pm.project", "view", row.project)
    except PolicyDenied:
        names = {}
    if names.get("name") == "PLAIN" and fields["project_id"] == "PLAIN":
        values["project_name"] = row.project.name
    return policy.project(RESOURCE, "view", row, values)


class BudgetPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "project_id")


class MonthlyBudgets(BusinessListView):
    resource_code = RESOURCE
    pagination_class = BudgetPagination
    # 经办人保存后应先看到刚登记的版本。主键公开，排序不依赖隐藏字段。
    ordering = ("-pk",)
    writable_fields = required_fields = CREATE

    @projected_list
    def get(self, request):
        response = super().get(request)
        try:
            self.policy.require_query_fields(RESOURCE, "view", ("period_month",))
            response.data["filter_fields"] = ["period_month"]
        except PolicyDenied:
            response.data["filter_fields"] = []
        return response

    def queryset(self):
        rows = budgets()
        for field in ("period_month", "project_id"):
            if field not in self.request.query_params:
                continue
            self.policy.require_query_fields(RESOURCE, "view", (field,))
            value = self.request.query_params[field]
            if field == "period_month":
                value = period(value)
            elif not value.isascii() or not value.isdecimal() or len(value) > 19:
                raise ValidationError("请选择有效的项目。")
            else:
                value = positive_id(int(value))
            rows = rows.filter(**{field: value})
        return rows

    def present(self, row):
        fields = self.policy.read_fields(RESOURCE, "view", row)
        projected = budget_data(self.policy, row, fields)
        commands = {"actions": [], "action_fields": {}}
        if row.pk == row.latest_id and all(fields[key] == "PLAIN" for key in REVIEW):
            commands = command_projection(self.policy, RESOURCE, row, COMMANDS,
                available=lambda action: action == "revise" or (calendar_budget(row) and row.status_code == ConfirmationStatus.DRAFT))
        if fields["daily_breakdown"] == "PLAIN":
            commands["actions"].insert(0, "detail")
        return {**projected, **commands} if commands["actions"] else projected

    def create(self, context, data):
        project = related(context, "pm.project", Project.objects.select_for_update(), pk=positive_id(data["project_id"]))
        check_target(context, RESOURCE, project.department_id, data)
        return record_monthly_target(project_id=project.pk, period_month=period(data["period_month"]),
            request_key=request_key(self.request, RESOURCE), actor_id=context.current_user().pk, split_by_calendar=True,
            **{key: data[key] for key in AMOUNTS})


class BudgetCommand(RowCommand):
    """业务服务统一按项目加锁，重试同一更正保留原版本。"""
    resource_code = RESOURCE
    specs = COMMANDS
    lock_row_first = False

    def get_queryset(self):
        return budgets()

    def apply(self, context, row, data):
        # 项目可能在选择记录后转交部门。拿到父锁再按最新归属复核读、写范围。
        row.project = Project.objects.select_for_update().get(pk=row.project_id)
        context.require_object(RESOURCE, self.action, row)
        if data:
            context.require_write_fields(RESOURCE, self.action, row, data.keys())
        fields = context.read_fields(RESOURCE, "view", row)
        if any(fields[key] != "PLAIN" for key in REVIEW):
            raise PolicyDenied("field")
        actor = context.current_user().pk
        if self.action == "confirm":
            if not calendar_budget(row):
                raise ValidationError("请基于该历史版本重新填报月度目标，按有效自然日分解后再确认新版本。")
            return confirm_monthly_target(row.pk, actor_id=actor)
        return record_monthly_target(project_id=row.project_id, period_month=row.period_month, supersedes_id=row.pk,
            request_key=request_key(self.request, RESOURCE + ".revise"), actor_id=actor, split_by_calendar=True, **data)


class BudgetDetail(ResourceAPIView):
    """逐日读取该版本已落库的金额。沿用每项月度目标的明文权，旧权重版本继续保留。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        row = related(self.policy, RESOURCE, budgets(), pk=pk)
        fields = self.policy.read_fields(RESOURCE, "view", row)
        result = budget_data(self.policy, row, fields)
        if all(fields[key] == "PLAIN" for key in ("daily_breakdown", "period_month", "budget_rule")) and calendar_budget(row):
            dates = {}
            amounts = {"GSV": "target_gsv", "SETTLEMENT": "target_settlement"}
            for line in row.breakdowns.order_by("business_date", "line_no"):
                entry = dates.setdefault(line.business_date, {"business_date": line.business_date})
                field = amounts.get(line.metric_code)
                if field and fields[field] == "PLAIN":
                    entry[field] = format(line.target_value, ".6f" if field == "target_gsv" else ".2f")
            result["sections"] = [{"title": "每日目标分解（尾差已计入最后一天）", "rows": list(dates.values())}]
        return Response(result)


urlpatterns = [path("monthly-targets/", MonthlyBudgets.as_view()), path("monthly-targets/<int:pk>/", BudgetDetail.as_view())]
urlpatterns += [path(f"monthly-targets/<int:pk>/{code}/", BudgetCommand.as_view(action_map={"post": code})) for code in COMMANDS]
