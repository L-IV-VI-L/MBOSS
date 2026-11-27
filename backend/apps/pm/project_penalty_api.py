"""项目详情内办理经理月扣罚，按项目当前、业务月和登记时的部门分别校验。"""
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
from .models import ConfirmationStatus, Project
from .services.close_review import month_versions
from .services.health_review import actor_memberships
from .services.operations import _project_lock
from .services.project_penalties import month_sources, penalty_baseline, register_penalty
from .services.revenue_estimates import get_project_penalty_estimate_review
from .services.sales_expenses import expense_month, is_active_month
from .workbench_params import request_key
from .workbench_specs import PENALTY_ACTION, PENALTY_COMMAND


RESOURCE = "pm.project"
REQUIRED = PENALTY_COMMAND[1][0]


class PenaltyMonth:
    """本月三项金额的可见范围取交集，避免通过扣罚后金额倒推隐藏字段。"""
    def __init__(self, policy, project, month):
        self.report, self.finance = month_sources(project, month)
        month_version = month_versions(month).filter(project_id=project.pk).first()
        if not month_version:
            raise PolicyDenied("scope")
        self.version = self.report.project_version if self.report else month_version
        self.targets = [project, *(Ownership(department_id=pk) for pk in
                                    sorted({month_version.department_id, self.version.department_id}))]
        self.plain = None
        for target in self.targets:
            states = policy.read_fields(RESOURCE, "view", target)
            readable = {key for key, value in states.items() if value == "PLAIN"}
            self.plain = readable if self.plain is None else self.plain & readable
        if not {"penalty_month", "project_penalty"} <= self.plain:
            raise PolicyDenied("field")

    def require_write(self, policy):
        if not {"penalty_version", "status_code"} <= self.plain:
            raise PolicyDenied("field")
        for target in self.targets:
            policy.require_write_fields(RESOURCE, PENALTY_ACTION, target, REQUIRED)


class PenaltyPanel(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @transaction.atomic
    def get(self, request, pk):
        validate_query(request, ("penalty_month",))
        month = expense_month(request.query_params["penalty_month"]) if "penalty_month" in request.query_params else timezone.localdate().replace(day=1)
        project = related(self.policy, RESOURCE, Project.objects.select_for_update(), pk=pk)
        source = PenaltyMonth(self.policy, project, month)
        chosen = source.report or source.finance
        value = chosen.project_penalty if chosen else None
        values = {"penalty_month": month.isoformat()[:7], "project_penalty": format(value, ".2f") if value is not None else None,
                  "editable": False}
        if value is not None:
            values["source_label"] = "部门经理登记" if source.report else "已确认月度财务输入"
        if source.report and "penalty_reference" in source.plain:
            values["penalty_reference"] = source.report.source_reference
        if "estimate_before_penalty" in source.plain:
            estimate = project.revenue_estimates.filter(period_month=month, status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").first()
            review = get_project_penalty_estimate_review(project_id=pk, estimate_id=estimate.pk) if estimate else None
            status = review["review_status"] if review else "ESTIMATE_UNCONFIRMED"
            valid = status in {"READY", "PENALTY_SOURCE_MISSING", "PENALTY_UNRECORDED", "PENALTY_NEGATIVE"}
            values.update(estimate_before_penalty=review["estimate"]["estimated_amount"] if valid else None, review_status=status)
            if "estimate_after_penalty" in source.plain:
                values["estimate_after_penalty"] = review["adjusted_estimated_amount"] if review else None
        try:
            source.require_write(self.policy)
        except PolicyDenied:
            pass
        else:
            if is_active_month(project, month) and "MANAGER" in actor_memberships(project, request.user.pk, timezone.localdate()):
                values.update(editable=True, penalty_version=penalty_baseline(source.report, source.finance))
        record_read(actor=request.user, resource=RESOURCE, action="view", target=pk)
        return Response(values, headers={"Cache-Control": "private, no-store"})


class PenaltyCommand(RowCommand):
    resource_code = RESOURCE
    specs = {PENALTY_ACTION: PENALTY_COMMAND[1]}

    def get_queryset(self):
        return Project.objects.all()

    def apply(self, context, row, data):
        project = _project_lock(row.pk)
        month = expense_month(data["penalty_month"])
        source = PenaltyMonth(context, project, month)
        source.require_write(context)
        register_penalty(project, month, source.version, data, context.current_user().pk,
                         request_key(self.request, f"project.penalty.{row.pk}"), source.report, source.finance)


urlpatterns = [
    path("projects/<int:pk>/penalties/", PenaltyPanel.as_view()),
    path("projects/<int:pk>/penalties/register/", PenaltyCommand.as_view(action_map={"post": PENALTY_ACTION})),
]
