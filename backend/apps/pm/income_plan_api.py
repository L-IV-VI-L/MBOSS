"""项目档案按业务日期回读收入约定。合同、月度经营及财务安排各自按字段、动作与版本控制。"""
from django.db import transaction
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
from .services.revenue_estimates import previous_gsv_source, settlement_preview
from .workbench_params import day
from .workbench_specs import specs


PLAN_FIELDS = {"invoice_terms": ("invoice_tax_rate",), "collection_plan": ("expected_collection_on",),
               "settlement_terms": ("settlement_rate", "base_service_fee")}


def can_read_plan(states):
    return states.get("effective_on") == "PLAIN" and any(states.get(key) == "PLAIN" for keys in PLAN_FIELDS.values() for key in keys)


def readable_command(states, action):
    return all(states.get(key) == "PLAIN" for key in ("effective_on", "plan_version", "status_code", *PLAN_FIELDS[action]))


class ProjectIncomePlan(ResourceAPIView):
    resource_code = "pm.project"
    action_map = {"get": "view"}

    @transaction.atomic
    def get(self, request, pk):
        validate_query(request, ("effective_on",))
        project = related(self.policy, self.resource_code, Project.objects.select_for_update(), pk=pk)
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
        contract_fields = [key for key in ("settlement_rate", "base_service_fee", "invoice_tax_rate")
                           if states.get(key) == "PLAIN"]
        if contract_fields:
            terms = contract_on(project, selected)
            for key in contract_fields:
                value = getattr(terms, key) if terms else None
                values[key] = format(value, "f") if value is not None else None
            if "invoice_terms" in editable or "settlement_terms" in editable:
                values["terms_version"] = terms.revision_no if terms else 0
        if all(states.get(key) == "PLAIN" for key in ("settlement_preview", "settlement_rate", "base_service_fee", "starts_on", "ends_on")):
            month = selected.replace(day=1)
            source = previous_gsv_source(project, month)
            if source:
                try:
                    metric = self.policy.read_fields("pm.month_metric", "view", source)
                except PolicyDenied:
                    metric = {}
                # 按来源冻结部门核验项目、月份及金额，避免通过预估反推受限 GSV。
                if any(metric.get(key) != "PLAIN" for key in ("project_id", "period_month", "final_gsv")):
                    source = None
            values["settlement_preview"] = settlement_preview(project, month, source)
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
