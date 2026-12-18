"""在班次工作台回查场次违规事实，沿现有实播和排班原单裁剪关联字段。"""

from django.urls import path
from rest_framework.response import Response
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, related
from apps.rbac.services.policy import PolicyDenied
from .models import LiveSession
from .violations_models import Violation
from . import violation_workflow as workflow
from .violation_declaration import ENTRY, ENTRY_RESOURCE

FACT_FIELDS = (
    "id",
    "project_id",
    "session_id",
    "occurred_at",
    "occurrence_count",
    "level_code",
    "assessment_point",
    "description",
    "action_code",
    "stop_duration_minutes",
    "restriction_ends_at",
    "treatment_note",
    "correction_reason",
    "source_reference",
    "revision_no",
    "status_code",
)


class Violations(BusinessListView):
    resource_code = "pm.violation"
    action_map = {"get": "view"}
    ordering = ("-occurred_at", "-pk")

    @projected_list
    def get(self, request):
        response = super().get(request)
        ability = self.policy.create_capabilities(ENTRY_RESOURCE, ENTRY)
        response.data["register_violation"] = ability["can_create"] and set(ENTRY) <= set(ability["create_fields"]) and all(
            workflow.permitted(self.policy.require_action, resource, "view") for resource in ("pm.participant", "pm.shift"))
        response.data["view_violation_rules"] = workflow.rule_access(self.policy)
        return response

    def queryset(self):
        self.policy.require_action("pm.live_session", "view")
        visible = self.policy.scope("pm.live_session", "view").filter(LiveSession.objects.all())
        return Violation.objects.filter(
            session_id__in=visible.values("pk"), session__planned_shift__isnull=False
        ).select_related(
            "session__project_version",
            "session__project_room__project",
            "session__planned_shift__project_version",
            "session__planned_shift__project_room__project",
            "project",
        )

    def present(self, row):
        session = row.session
        live_fields = self.policy.read_fields("pm.live_session", "view", session)
        data = {key: getattr(row, key) for key in FACT_FIELDS}
        if live_fields["business_date"] == "PLAIN":
            data["business_date"] = session.business_date
        if live_fields["planned_shift_id"] == "PLAIN":
            try:
                shift = session.planned_shift
                fields = self.policy.read_fields("pm.shift", "view", shift)
                data["planned_shift_id"] = shift.pk
                if fields["shift_code"] == "PLAIN":
                    data["shift_code"] = shift.shift_code
            except PolicyDenied:
                pass
        return self.policy.project(self.resource_code, "view", row, data)


class ViolationDetail(ResourceAPIView):
    resource_code = "pm.violation"
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        ledger = Violations()
        ledger.policy = self.policy
        row = related(self.policy, self.resource_code, ledger.queryset(), pk=pk)
        response = Response({**ledger.present(row), **workflow.flow_detail(self.policy, row)})
        response["Cache-Control"] = "private, no-store"
        return response


urlpatterns = [
    *workflow.urlpatterns,
    path("violations/", Violations.as_view()),
    path("violations/<int:pk>/", ViolationDetail.as_view()),
]
