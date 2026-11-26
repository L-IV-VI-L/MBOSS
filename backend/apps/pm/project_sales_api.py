"""项目销售费用办理入口。按当前项目和所查业务月的历史部门同时裁剪。"""
from django.urls import path
from django.utils import timezone

from apps.infra.api.pagination import APIPagination
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.api.row_commands import RowCommand
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import Project
from .services.close_review import month_versions
from .services.health_review import actor_memberships
from .services.operations import _project_lock
from .services.sales_expenses import expense_month, is_active_month, register_expense
from .workbench_params import request_key
from .workbench_specs import SALES_ACTION, SALES_COMMAND


RESOURCE = "pm.project"
FIELDS = SALES_COMMAND[1][0]
READ = {"expense_month", "sales_expense"}


def month_access(policy, project, month):
    """历史金额同时满足当期和现时范围，字段读权在两处取交集。"""
    latest = project.sales_reports.filter(period_month=month).select_related("project_version").order_by("-revision_no").first()
    # 月中转部门后，已登记的整条月版本链继续使用首次登记时的项目版本。
    version = latest.project_version if latest else month_versions(month).filter(project_id=project.pk).first()
    if not version:
        raise PolicyDenied("scope")
    owner = Ownership(department_id=version.department_id)
    current = policy.read_fields(RESOURCE, "view", project)
    historical = policy.read_fields(RESOURCE, "view", owner)
    plain = {key for key in current if current[key] == historical.get(key) == "PLAIN"}
    if not READ.issubset(plain):
        raise PolicyDenied("field")
    return version, plain, latest


def require_entry(policy, project, owner, plain):
    """在当前项目及历史部门分别检查同一动作的全部写字段。"""
    if not {"expense_version", "status_code"}.issubset(plain):
        raise PolicyDenied("field")
    for target in (project, owner):
        policy.require_write_fields(RESOURCE, SALES_ACTION, target, FIELDS)


class ExpenseHistoryPage(APIPagination):
    """只在选定项目业务月内翻页。"""
    allowed_query_params = ("page", "page_size", "expense_month")


class SalesPanel(ResourceAPIView):
    """返回本月手工总额、版本及该账号可办理的动作。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk):
        project = related(self.policy, RESOURCE, Project.objects.all(), pk=pk)
        month = timezone.localdate().replace(day=1)
        if "expense_month" in request.query_params:
            month = expense_month(request.query_params["expense_month"])
        version, plain, latest = month_access(self.policy, project, month)
        revision = latest.revision_no if latest else 0
        history = project.sales_reports.filter(period_month=month, revision_no__lte=revision).order_by("-revision_no")
        pagination = ExpenseHistoryPage()
        page = pagination.paginate_queryset(history, request)
        results = []
        for item in page:
            row = {"sales_expense": format(item.sales_expense, ".2f")}
            if "expense_version" in plain:
                row["expense_version"] = item.revision_no
            if "sales_reference" in plain:
                row["sales_reference"] = item.source_reference
            results.append(row)
        response = pagination.get_paginated_response(results)
        amount = latest.sales_expense if latest else None
        response.data.update(expense_month=month.isoformat()[:7], sales_expense=format(amount, ".2f") if amount is not None else None,
                             editable=False)
        try:
            require_entry(self.policy, project, Ownership(department_id=version.department_id), plain)
        except PolicyDenied:
            pass
        else:
            if is_active_month(project, month) and "MANAGER" in actor_memberships(project, request.user.pk, timezone.localdate()):
                response.data.update(editable=True, expense_version=revision)
        record_read(actor=request.user, resource=RESOURCE, action="view", target=pk)
        response["Cache-Control"] = "private, no-store"
        return response


class SalesCommand(RowCommand):
    """在项目与权限控制锁内追加手工填报及审计记录。"""
    resource_code = RESOURCE
    specs = {SALES_ACTION: SALES_COMMAND[1]}

    def get_queryset(self):
        return Project.objects.all()

    def apply(self, context, row, data):
        # 办理今日已生效的转部门后，在同一事务中再授权。
        project = _project_lock(row.pk)
        month = expense_month(data["expense_month"])
        version, plain, _ = month_access(context, project, month)
        require_entry(context, project, Ownership(department_id=version.department_id), plain)
        register_expense(project, month, version, data, context.current_user().pk, request_key(self.request, f"project.sales.{row.pk}"))


urlpatterns = [
    path("projects/<int:pk>/sales-expenses/", SalesPanel.as_view()),
    path("projects/<int:pk>/sales-expenses/register/", SalesCommand.as_view(action_map={"post": SALES_ACTION})),
]
