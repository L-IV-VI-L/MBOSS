"""项目详情的健康灯历史及提报、复核入口，按项目字段授权和当前成员身份办理。"""
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from apps.infra.api.pagination import APIPagination
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .models import Project, ProjectHealthRequest
from .services.health_review import actor_memberships, eligible_reviewer, propose_health, review_health
from .workbench_params import request_key
from .workbench_specs import HEALTH_COMMANDS


RESOURCE = "pm.project"
SPECS = {action: spec for action, (_, spec) in HEALTH_COMMANDS.items()}
READ_HISTORY = ("health_request_id", "health_review_status")


def viewable(states, fields):
    return all(states.get(field) == "PLAIN" for field in fields)


def request_values(policy, project, item):
    """时间和原因按各自字段裁剪。同一接口支持普通成员单独查看已授予的历史信息。"""
    return policy.project(RESOURCE, "view", project, {
        "health_request_id": item.pk, "proposed_health_code": item.proposed_code, "health_reason": item.reason,
        "health_review_status": item.status_code, "health_review_note": item.review_note,
        "health_proposed_at": item.created_at, "health_reviewed_at": item.reviewed_at,
        "health_applied_revision": item.applied_version.revision_no if item.applied_version_id else None,
    })


def required_reads(action):
    return (*READ_HISTORY, "health_code", "expected_revision_no") if action == "propose_health" else (
        *READ_HISTORY, "health_code", "proposed_health_code", "health_reason")


class HealthPanel(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view"}

    def get(self, request, pk):
        project = related(self.policy, RESOURCE, Project.objects.all(), pk=pk)
        states = self.policy.read_fields(RESOURCE, "view", project)
        if not viewable(states, READ_HISTORY):
            raise PolicyDenied("field")
        history = project.health_requests.select_related("submit_member", "applied_version").order_by("-pk")
        pending = history.filter(status_code=ProjectHealthRequest.Status.PENDING).first()
        pagination = APIPagination()
        pagination.allowed_query_params = (*pagination.allowed_query_params, "health_request_id")
        value = request.query_params.get("health_request_id")
        if value is not None:
            if not value.isascii() or not value.isdigit() or len(value) > 19:
                raise ValidationError("请选择有效的健康灯原单编号。")
            history = history.filter(pk=positive_id(int(value)))
        page = pagination.paginate_queryset(history, request)
        user_id = self.policy.current_user().pk
        today = timezone.localdate()
        roles = actor_memberships(project, user_id, today)
        active = project.status_code == Project.Status.ONGOING and project.starts_on <= today and (
            project.ends_on is None or project.ends_on >= today)

        def available(action):
            if not viewable(states, required_reads(action)):
                return False
            if action == "propose_health":
                return active and pending is None and "PROJECT_LEAD" in roles
            return (active or action == "reject_health") and eligible_reviewer(roles.get("MANAGER"), user_id, pending)

        response = pagination.get_paginated_response([request_values(self.policy, project, item) for item in page])
        # 即使负责人正在看第二页，提报和复核始终作用于当前版本和当前待审原单。
        response.data.update(command_projection(self.policy, RESOURCE, project, SPECS, available=available))
        response.data["project"] = self.policy.project(RESOURCE, "view", project, {
            "health_code": project.health_code, "expected_revision_no": project.current_revision_no})
        response.data["pending"] = request_values(self.policy, project, pending) if pending else None
        response["Cache-Control"] = "private, no-store"
        return response


class HealthCommand(RowCommand):
    resource_code = RESOURCE
    specs = SPECS

    def get_queryset(self):
        return Project.objects.all()

    def apply(self, context, row, data):
        if not viewable(context.read_fields(RESOURCE, "view", row), required_reads(self.action)):
            raise PolicyDenied("field")
        actor = context.current_user().pk
        if self.action == "propose_health":
            return propose_health(project_id=row.pk, actor_id=actor, proposed_code=data["proposed_health_code"],
                reason=data["health_reason"], expected_revision=positive_id(data["expected_revision_no"]),
                request_key=request_key(self.request, f"project.health.{row.pk}"))
        return review_health(project_id=row.pk, actor_id=actor, request_id=positive_id(data["health_request_id"]),
                             approve=self.action == "approve_health", note=data.get("health_review_note", ""))


urlpatterns = [path("projects/<int:pk>/health/", HealthPanel.as_view())]
for action in SPECS:
    urlpatterns.append(path(f"projects/<int:pk>/health/{action}/", HealthCommand.as_view(action_map={"post":action})))
