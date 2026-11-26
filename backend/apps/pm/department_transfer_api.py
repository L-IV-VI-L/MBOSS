"""项目档案内办理转部门。复核同时核验转出、转入的动作范围和当前登录身份。"""

from django.urls import path
from django.utils import timezone
from apps.infra.api.pagination import APIPagination
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .models import Project
from .services.department_transfers import OPEN, Status, propose_transfer, require_reviewer, review_transfer
from .services.health_review import actor_memberships
from .transfer_declaration import COMMANDS
from .workbench_params import day, request_key

RESOURCE = "pm.project"
HISTORY = ("transfer_id", "transfer_status")
REVIEW = (*HISTORY, "transfer_from", "transfer_to", "transfer_effective_on", "transfer_reason")


def has_fields(states, keys):
    return all(states.get(key) == "PLAIN" for key in keys)


def present(policy, project, item):
    review_note = item.lapse_reason if item.status_code == Status.LAPSED else item.review_note
    return policy.project(
        RESOURCE,
        "view",
        project,
        {
            "transfer_id": item.pk,
            "transfer_status": item.status_code,
            "transfer_reason": item.reason,
            "transfer_from": item.from_department.name,
            "transfer_to": item.to_department.name,
            "transfer_effective_on": item.effective_on,
            "transfer_review_note": review_note,
            "transfer_submitted_at": item.created_at,
            "transfer_reviewed_at": item.reviewed_at,
            "transfer_applied_at": item.applied_at,
        },
    )


class TransferPanel(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk):
        policy = self.policy
        project = related(policy, RESOURCE, Project.objects.all(), pk=pk)
        states = policy.read_fields(RESOURCE, "view", project)
        if not has_fields(states, HISTORY):
            raise PolicyDenied("field")
        rows = project.department_transfers.select_related(
            "from_department", "to_department", "submit_member__employee"
        ).order_by("-pk")
        pager = APIPagination()
        page = pager.paginate_queryset(rows, request)
        current = rows.filter(status_code__in=OPEN).first()
        roles = actor_memberships(project, policy.current_user().pk, timezone.localdate())

        def available(action):
            if action == "propose_transfer":
                return (
                    not current
                    and project.status_code == Project.Status.ONGOING
                    and "MANAGER" in roles
                    and has_fields(states, (*HISTORY, "department_id", "expected_revision_no"))
                )
            if not current or current.status_code != Status.PENDING or not has_fields(states, REVIEW):
                return False
            try:
                require_reviewer(policy, current, action)
                return True
            except PolicyDenied:
                return False

        response = pager.get_paginated_response([present(policy, project, item) for item in page])
        response.data.update(command_projection(policy, RESOURCE, project, COMMANDS, available=available))
        response.data["active"] = present(policy, project, current) if current else None
        response.data["project"] = policy.project(
            RESOURCE,
            "view",
            project,
            {"department_id": project.department_id, "expected_revision_no": project.current_revision_no},
        )
        response["Cache-Control"] = "private, no-store"
        return response


class TransferCommand(RowCommand):
    resource_code = RESOURCE
    specs = COMMANDS

    def get_queryset(self):
        return Project.objects.all()

    def apply(self, context, row, data):
        states = context.read_fields(RESOURCE, "view", row)
        if self.action == "propose_transfer":
            if not has_fields(states, (*HISTORY, "department_id", "expected_revision_no")):
                raise PolicyDenied("field")
            target = related(
                context,
                "hr.department",
                Department.objects.filter(is_active=True),
                pk=positive_id(data["target_department_id"]),
            )
            if context.read_fields("hr.department", "view", target).get("name") != "PLAIN":
                raise PolicyDenied("field")
            return propose_transfer(
                policy=context,
                project_id=row.pk,
                target=target,
                effective_on=day(data["transfer_effective_on"]),
                reason=data["transfer_reason"],
                expected_revision=positive_id(data["expected_revision_no"]),
                request_key=request_key(self.request, f"project.transfer.{row.pk}"),
            )
        if not has_fields(states, REVIEW):
            raise PolicyDenied("field")
        return review_transfer(
            policy=context,
            project_id=row.pk,
            transfer_id=positive_id(data["transfer_id"]),
            approve=self.action == "approve_transfer",
            note=data.get("transfer_review_note", ""),
        )


urlpatterns = [path("projects/<int:pk>/department-transfers/", TransferPanel.as_view())]
for action in COMMANDS:
    urlpatterns.append(
        path(
            f"projects/<int:pk>/department-transfers/{action}/",
            TransferCommand.as_view(action_map={"post": action}),
        )
    )
