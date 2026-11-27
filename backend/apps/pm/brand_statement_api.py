"""按项目和业务月查看品牌对账，项目当前部门经理凭品牌确认单登记或更正。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.api.row_commands import RowCommand
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import MonthlyMetric, Project
from .services.brand_statements import confirmed_month, register_statement
from .services.close_review import month_versions
from .services.operating_rollups import stale_rollup_session_ids
from .services.month_results import _month_end
from .services.operations import monthly_refund_rate
from .services.health_review import actor_memberships
from .services.sales_expenses import expense_month
from .workbench_params import request_key
from .workbench_specs import STATEMENT_ACTION, STATEMENT_COMMAND

PROJECT = "pm.project"
METRIC = "pm.month_metric"
WRITES = STATEMENT_COMMAND[1][0]


def visible_fields(policy, resource, targets):
    """当前部门及来源历史部门均有明文权限才显示对应字段。"""
    return set.intersection(*({key for key, state in policy.read_fields(resource, "view", target).items()
                               if state == "PLAIN"} for target in targets))


def can_open(policy, project):
    target = Ownership(department_id=project.department_id)
    try:
        return ({"statement_month", "statement_amount"} <= visible_fields(policy, PROJECT, [target])
                and {"period_month", "final_gsv"} <= visible_fields(policy, METRIC, [target]))
    except PolicyDenied:
        return False


class StatementMonth:
    def __init__(self, policy, project, month):
        self.project = project
        self.month = month
        self.version = month_versions(month).filter(project_id=project.pk).first()
        rows = confirmed_month(project, month)
        self.current = rows.first()
        self.brand = rows.filter(source_system_code=MonthlyMetric.BRAND_STATEMENT).first()
        departments = {project.department_id}
        if self.version:
            departments.add(self.version.department_id)
        for row in (self.current, self.brand):
            if row:
                departments.add(row.project_version.department_id)
        self.in_period = (bool(self.version) and project.starts_on < _month_end(month)
                          and (project.ends_on is None or project.ends_on >= month))
        self.targets = [Ownership(department_id=pk) for pk in sorted(departments)]
        self.fields = visible_fields(policy, PROJECT, self.targets)
        self.metrics = visible_fields(policy, METRIC, self.targets)
        if not {"statement_month", "statement_amount"} <= self.fields or not {"period_month", "final_gsv"} <= self.metrics:
            raise PolicyDenied("field")
        # 正常更正保留已确认的项目归属，包括月中换部门前的原单。
        if self.current and not self.current.project_version.superseded_for_attribution:
            self.version = self.current.project_version

    def require_write(self, policy):
        if not set(WRITES) <= self.fields or not {"id", "source_summary", "revision_no"} <= self.metrics:
            raise PolicyDenied("field")
        for target in self.targets:
            policy.require_write_fields(PROJECT, STATEMENT_ACTION, target, WRITES)

    def payload(self, policy, actor):
        current, brand = self.current, self.brand
        result = {"period_month": self.month.strftime("%Y-%m"), "editable": False, "in_period": self.in_period,
                  "final_gsv": format(current.final_gsv, "f") if current and current.final_gsv is not None else None,
                  "has_statement": bool(brand)}
        if current and "total_gmv" in self.metrics:
            stale = current.no_live_invalidated_at or current.live_fact_invalidated_at or stale_rollup_session_ids([current]).get(current.pk)
            gmv = None if stale else current.total_gmv
            result["total_gmv"] = format(gmv, "f") if gmv is not None else None
            if "implied_refund_rate" in self.metrics:
                rate = monthly_refund_rate(gmv, current.final_gsv, current.gsv_confirmation_note)
                result["implied_refund_rate"] = format(rate, "f") if rate is not None else None
        if brand:
            if "statement_reference" in self.fields and "source_summary" in self.metrics:
                result["reference"] = brand.source_reference
            if "statement_received" in self.fields and "source_summary" in self.metrics:
                result["received_on"] = brand.input_manifest["brand_statement"]["received_on"]
        if current and "revision_no" in self.metrics:
            result["revision_no"] = current.revision_no
        try:
            self.require_write(policy)
        except PolicyDenied:
            return result
        if self.in_period and "MANAGER" in actor_memberships(self.project, actor, timezone.localdate()):
            result.update(editable=True, baseline=current.pk if current else 0)
        return result


class StatementPanel(ResourceAPIView):
    resource_code = PROJECT
    action_map = {"get": "view"}

    @transaction.atomic
    def get(self, request, pk):
        validate_query(request, ("period_month",))
        month = (expense_month(request.query_params["period_month"]) if "period_month" in request.query_params
                 else timezone.localdate().replace(day=1))
        project = related(self.policy, PROJECT, Project.objects.select_for_update(), pk=pk)
        source = StatementMonth(self.policy, project, month)
        values = source.payload(self.policy, request.user.pk)
        record_read(actor=request.user, resource=PROJECT, action="view", target=project.pk)
        if source.current:
            record_read(actor=request.user, resource=METRIC, action="view", target=source.current.pk)
        return Response(values, headers={"Cache-Control": "private, no-store"})


class StatementCommand(RowCommand):
    resource_code = PROJECT
    specs = {STATEMENT_ACTION: STATEMENT_COMMAND[1]}

    def get_queryset(self):
        return Project.objects.all()

    def apply(self, context, project, data):
        month = expense_month(data["statement_month"])
        source = StatementMonth(context, project, month)
        source.require_write(context)
        if not source.in_period:
            raise ValidationError("该业务月没有有效项目版本。")
        register_statement(project, month, source.version, source.current, source.brand, data, context.current_user().pk,
                           request_key(self.request, f"brand-gsv.{project.pk}"))


urlpatterns = [path("projects/<int:pk>/brand-statements/", StatementPanel.as_view()),
               path("projects/<int:pk>/brand-statements/register/", StatementCommand.as_view(action_map={"post": STATEMENT_ACTION}))]
