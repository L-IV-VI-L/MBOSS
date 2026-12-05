"""关联项目实际角色，提供计薪方案的无写入试算及确认。"""

import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.models import Project, ProjectMember, ProjectRoom, SettlementFeedback
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user

from .custom_commission_month_api import CommissionMonth
from .monthly_roi_api import month_value
from .project_plan_declaration import MONTH_FIELDS, REQUIRED, RESOURCE, WRITE
from .services.project_pay_review import review_paid_month
from .services.project_role_plans import (
    compile_scheme,
    paid_rows,
    publish,
    trial_scheme,
)
from .workbench_actions import business_date
from .services.performance_inputs import settlement_fields


def target(context, data):
    member = related(
        context,
        "pm.member",
        ProjectMember.objects.select_related("project").filter(status_code="CONFIRMED"),
        pk=positive_id(data["member_id"]),
    )
    fields = context.read_fields("pm.member", "view", member)
    if any(fields[key] != "PLAIN" for key in ("role_code", "project_room_id")):
        raise PolicyDenied("field")
    related(context, "pm.project", Project.objects.all(), pk=member.project_id)
    if member.project_room_id:
        related(context, "pm.project_room", ProjectRoom.objects.all(), pk=member.project_room_id)
    check_target(context, RESOURCE, member.project.department_id, data)
    return member


def projected(policy, row):
    snap = row.trial_snapshot
    data = policy.project(
        RESOURCE,
        "view",
        row,
        {
            "id": row.pk,
            "project_id": row.project_id or row.project_room.project_id,
            "project_room_id": row.project_room_id,
            "role_code": row.role_code,
            "plan_name": row.plan.name,
            "plan_version_id": row.plan_version_id,
            "valid_from": row.valid_from,
            "valid_to": row.valid_to,
            "expected": snap["samples"][0]["expected"],
            "scheme": json.dumps(snap["scheme"], ensure_ascii=False),
            "sample": json.dumps(snap["sample"], ensure_ascii=False),
        },
    )

    try:
        policy.require_object(RESOURCE, "review_month", row)
        writable = policy.object_write_fields(RESOURCE, "review_month", row, MONTH_FIELDS)
        if policy.read_fields(RESOURCE, "view", row)["month_result"] == "PLAIN" and {
            "member_id",
            "period_month",
            "version",
        } <= set(writable):
            amounts = settlement_fields(row.plan_version.input_schema)
            needs_settlement = bool(amounts)
            if not needs_settlement or {"settlement_feedback_id", "coverage_note"} <= set(writable):
                data["month_fields"] = writable
                data["needs_settlement"] = needs_settlement
                data["settlement_fields"] = amounts
    except PolicyDenied:
        pass
    return data


class ProjectPlans(BusinessListView):
    resource_code = RESOURCE
    writable_fields = WRITE
    required_fields = REQUIRED

    def queryset(self):
        return paid_rows()

    def present(self, row):
        return projected(self.policy, row)

    def create(self, context, data):
        member = target(context, data)
        return publish(
            member,
            data["plan_name"],
            business_date(data["valid_from"]),
            business_date(data["valid_to"]) if data.get("valid_to") else None,
            data["scheme"],
            data["sample"],
            data["expected"],
            context.current_user().pk,
        )


class Trial(ProjectPlans):
    action_map = {"post": "create"}

    def post(self, request):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(data) not in (
            {"member_id", "scheme"},
            {"member_id", "scheme", "sample"},
        ):
            raise ValidationError("试算字段无效。")
        member = target(self.policy, dict.fromkeys(REQUIRED) | data)
        compiled = compile_scheme(member.role_code, data["scheme"])
        result = {"inputs": [item["code"] for item in compiled["input_schema"]]}
        if "sample" in data:
            result["amount"] = trial_scheme(compiled, data["sample"])
        return Response(result)


class BindPaid(ProjectPlans):
    action_map = {"post": "create"}
    required_fields = ("member_id", "valid_from")
    writable_fields = (*required_fields, "valid_to")

    def post(self, request, pk):
        return super().post(request)

    def create(self, context, data):
        source = related(context, RESOURCE, paid_rows(), pk=self.kwargs["pk"])
        states = context.read_fields(RESOURCE, "view", source)
        if any(
            states[key] != "PLAIN"
            for key in ("scheme", "sample", "expected", "plan_version_id", "role_code", "plan_name")
        ):
            raise PolicyDenied("field")
        member = target(context, dict.fromkeys(REQUIRED) | data)
        snap = source.trial_snapshot
        return publish(
            member,
            source.plan.name,
            business_date(data["valid_from"]),
            business_date(data["valid_to"]) if data.get("valid_to") else None,
            snap["scheme"],
            snap["sample"],
            snap["samples"][0]["expected"],
            context.current_user().pk,
            source=source,
        )


class MonthReview(ProjectPlans):
    action_map = {"post": "review_month"}

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if (
            not isinstance(data, dict)
            or not {"member_id", "period_month"} <= data.keys()
            or data.keys() - set(MONTH_FIELDS)
        ):
            raise ValidationError("请核对月度初审字段。")
        if "version" in data and (not isinstance(data["version"], str) or len(data["version"]) != 64):
            raise ValidationError("请重新读取核对版本。")
        if "reason" in data and (not isinstance(data["reason"], str) or len(data["reason"]) > 500):
            raise ValidationError("更正原因最多 500 字。")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            binding = related(policy, RESOURCE, paid_rows(), pk=pk)
            policy.require_object(RESOURCE, "review_month", binding)
            policy.require_write_fields(RESOURCE, "review_month", binding, data.keys())
            if policy.read_fields(RESOURCE, "view", binding)["month_result"] != "PLAIN":
                raise PolicyDenied("field")
            project_id = binding.project_id or binding.project_room.project_id
            member = related(
                policy,
                "pm.member",
                ProjectMember.objects.filter(
                    project_id=project_id, project_room_id=binding.project_room_id, role_code=binding.role_code
                ),
                pk=positive_id(data["member_id"]),
            )
            if any(
                policy.read_fields("pm.member", "view", member)[k] != "PLAIN"
                for k in ("employee_id", "role_code", "project_room_id")
            ):
                raise PolicyDenied("field")
            settlement_id = data.get("settlement_feedback_id")
            if settlement_id is not None:
                feedback = related(
                    policy,
                    "finance.income",
                    SettlementFeedback.objects.filter(project_id=project_id),
                    pk=positive_id(settlement_id),
                )
                amounts = settlement_fields(binding.plan_version.input_schema) or ("settlement_amount",)
                states = policy.read_fields("finance.income", "view", feedback)
                if any(states.get(field) != "PLAIN" for field in amounts):
                    raise PolicyDenied("field")
            from .custom_commission_month_api import require_duty_sources
            result = review_paid_month(
                binding,
                member,
                month_value(data["period_month"]),
                settlement_id,
                data.get("coverage_note"),
                version=data.get("version"),
                reason=data.get("reason"),
                actor=request.user.pk,
                authorize_sources=lambda keys, evidence: require_duty_sources(policy, evidence),
            )
            if "version" not in data:
                policy.project(RESOURCE, "view", binding, {"month_result": result["amount"]})
                return Response(result)
            record_change(
                actor=request.user,
                resource=RESOURCE + ".action.review_month",
                action="policy.write",
                target=result,
            )
        return Response(status=204)


urlpatterns = [
    path("custom-commission/month-review/", CommissionMonth.as_view()),
    path("project-plans/", ProjectPlans.as_view()),
    path("project-plans/trial/", Trial.as_view()),
    path("project-plans/<int:pk>/month-review/", MonthReview.as_view()),
    path("project-plans/<int:pk>/bind/", BindPaid.as_view()),
]
