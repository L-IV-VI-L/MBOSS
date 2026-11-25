"""项目档案按业务日期回读收入约定。两个来源各自按字段、动作与版本控制。"""
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.policy import PolicyDenied
from .models import ConfirmationStatus, Project
from .services.income_plan import contract_on, month_inputs
from .workbench_params import day
from .workbench_specs import specs


PLAN_FIELDS = {"invoice_terms": "invoice_tax_rate", "collection_plan": "expected_collection_on"}


def can_read_plan(states):
    return states.get("effective_on") == "PLAIN" and any(states.get(key) == "PLAIN" for key in PLAN_FIELDS.values())


def readable_command(states, action):
    return all(states.get(key) == "PLAIN" for key in ("effective_on", "plan_version", "status_code", PLAN_FIELDS[action]))


class ProjectIncomePlan(ResourceAPIView):
    resource_code = "pm.project"
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request, ("effective_on",))
        project = related(self.policy, self.resource_code, Project.objects.all(), pk=pk)
        states = self.policy.read_fields(self.resource_code, "view", project)
        if not can_read_plan(states):
            raise PolicyDenied("field")
        if "effective_on" in request.query_params:
            selected = day(request.query_params["effective_on"])
        else:
            selected = timezone.localdate()
            if states.get("starts_on") == "PLAIN":
                selected = max(selected, project.starts_on)
            if project.ends_on and states.get("ends_on") == "PLAIN":
                selected = min(selected, project.ends_on)
        in_period = project.starts_on <= selected and (not project.ends_on or selected <= project.ends_on)
        commands = {key: value for key, value in specs("project").items() if key in PLAN_FIELDS}
        editable = command_projection(self.policy, self.resource_code, project, commands,
            available=lambda action: readable_command(states, action) and project.status_code == Project.Status.ONGOING
            and in_period)["actions"]
        values = {"effective_on": selected, "editable": editable}
        if states.get("invoice_tax_rate") == "PLAIN":
            terms = contract_on(project, selected)
            rate = terms.invoice_tax_rate if terms else None
            values["invoice_tax_rate"] = format(rate, "f") if rate is not None else None
            if "invoice_terms" in editable:
                values["terms_version"] = terms.revision_no if terms else 0
        if states.get("expected_collection_on") == "PLAIN":
            latest, current = month_inputs(project, selected)
            values["expected_collection_on"] = current.expected_collection_on if current else None
            if "collection_plan" in editable:
                if latest and latest.status_code not in (ConfirmationStatus.CONFIRMED, ConfirmationStatus.VOID):
                    editable.remove("collection_plan")
                    values["pending_month_input"] = True
                else:
                    values["month_version"] = latest.revision_no if latest else 0
        record_read(actor=request.user, resource=self.resource_code, action="view", target=pk)
        return Response(values, headers={"Cache-Control": "private, no-store"})
