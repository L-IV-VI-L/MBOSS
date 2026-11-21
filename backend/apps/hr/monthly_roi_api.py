"""正式人力工作台的实播月绩效核对，按项目归属部门和当前字段授权办理。"""

import re
from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.models import ConfirmationStatus, Project, ProjectMember
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, positive_id
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import MemberPlan
from .monthly_roi_declaration import COMMANDS, REQUIRED, RESOURCE
from .services.monthly_roi_workbench import confirm_member_month, member_options, review_member_month


def members():
    return ProjectMember.objects.filter(
        project_room__isnull=False, status_code=ConfirmationStatus.CONFIRMED,
    ).select_related("project", "project_room__room", "employee")


def month_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        raise ValidationError("请选择有效业务月份。")
    try:
        return date.fromisoformat(value + "-01")
    except ValueError as exc:
        raise ValidationError("业务月份超出范围。") from exc


def read_selection(context, row, fields):
    states = context.read_fields(RESOURCE, "view", row)
    if any(states.get(key) != "PLAIN" for key in fields):
        raise PolicyDenied("field")


class Members(BusinessListView):
    resource_code = RESOURCE
    action_map = {"get": "view"}
    read_fields = {"id": "pk", "employee_name": "employee.full_name", "room_name": "project_room.room.name",
                   "role_name": "role_name_snapshot"}

    def queryset(self):
        return members()


class Review(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request, ("period_month", "employment_id", "member_plan_id"))
        row = self.policy.scope(RESOURCE, "view").get(members(), pk)
        month = month_value(request.query_params.get("period_month"))
        read_selection(self.policy, row, ("period_month", "choices", "employment_id", "member_plan_id"))
        selected = [request.query_params.get(key) for key in ("employment_id", "member_plan_id")]
        if selected == [None, None]:
            payload = self.policy.project(RESOURCE, "view", row, {"choices": True})
            payload["choices"] = member_options(row, month)
            return Response(payload)
        if not all(isinstance(v, str) and re.fullmatch(r"[1-9][0-9]{0,18}", v) for v in selected):
            raise ValidationError("请选择任用和房间角色方案。")
        report, _, _, _ = review_member_month(row, month, *(int(v) for v in selected))
        data = self.policy.project(RESOURCE, "view", row, {
            "status": report["status"], "personal_gsv": report["personal_gsv"], "personal_ad_spend": report["personal_ad_spend"],
            "roi": report["roi"], "version": report["version"], "evidence": True, "history": True, "plan_inputs": True,
        })
        if data.get("evidence") is True:
            data["evidence"] = {"issues": report["issues"], "participants": report["participants"]}
        if data.get("plan_inputs") is True:
            data["plan_inputs"] = report["plan_inputs"]
        if data.get("history") is True:
            data["history"] = {"rows": report["history"], "input_id": report["input_id"], "result_id": report["result_id"],
                               "result_status": report["result_status"], "adopted": report["adopted"]}
        states = self.policy.read_fields(RESOURCE, "view", row)
        if (all(states.get(key) == "PLAIN" for key in ("status", "history", "evidence", "personal_gsv", "personal_ad_spend", "roi", "version"))
            and (not report["plan_inputs"] or states.get("plan_inputs") == "PLAIN")
            and report["status"] == "COMPLETE" and not report["adopted"]):
            commands = command_projection(self.policy, RESOURCE, row, COMMANDS)
            if report["input_id"] is None or "reason" in commands["action_fields"].get("confirm", []):
                data.update(commands)
        return Response(data)


class Confirm(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "confirm"}

    def post(self, request, pk):
        validate_query(request)
        data = request.data
        if not isinstance(data, dict) or set(REQUIRED) - data.keys() or data.keys() - {*REQUIRED, "reason"}:
            raise ValidationError("请核对办理字段。")
        version = data["version"]
        reason = data.get("reason", "")
        if (not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version)
            or not isinstance(reason, str) or len(reason) > 500):
            raise ValidationError("核对版本或更正原因无效。")
        with transaction.atomic(), control_transaction():
            context = for_user(request.user)
            row = context.scope(RESOURCE, "view").get(members(), pk)
            # PM 先锁项目再改成员和实播；等待期间范围或主档可能变化，拿锁后重新取行。
            Project.objects.select_for_update().get(pk=row.project_id)
            row = context.scope(RESOURCE, "view").get(members(), pk)
            context.require_object(RESOURCE, "confirm", row)
            context.require_write_fields(RESOURCE, "confirm", row, data.keys())
            read_selection(context, row, ("period_month", "employment_id", "member_plan_id", "choices", "version", "status",
                                          "evidence", "history", "personal_gsv", "personal_ad_spend", "roi"))
            plan_id = positive_id(data["member_plan_id"])
            schema = MemberPlan.objects.filter(pk=plan_id, project_room_id=row.project_room_id, role_code=row.role_code).values_list(
                "plan_version__input_schema", flat=True).first()
            if schema and any(entry["code"] not in {"personal_gsv", "personal_ad_spend"} for entry in schema):
                read_selection(context, row, ("plan_inputs",))
            actor = context.current_user()
            result = confirm_member_month(row, month_value(data["period_month"]), positive_id(data["employment_id"]),
                                          plan_id, version, reason.strip(), actor.pk)
            record_change(actor=actor, resource=RESOURCE + ".action.confirm", action="policy.write", target=result)
        return Response(status=204)


urlpatterns = [path("monthly-roi/", Members.as_view()), path("monthly-roi/<int:pk>/", Review.as_view()),
               path("monthly-roi/<int:pk>/confirm/", Confirm.as_view())]
