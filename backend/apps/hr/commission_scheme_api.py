"""HR 创建方案与项目软关联的正式入口。项目和来源方案分别执行授权。"""

import json

from django.core.exceptions import ValidationError
from django.urls import path
from rest_framework.response import Response
from apps.pm.models import Project, ProjectRoom
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.declarations import Ownership
from apps.infra.api.pagination import validate_query
from .models import (
    CommissionScheme,
    Position,
    ProjectSchemeOption,
    PersonalSchemeChoice,
)
from .scheme_declaration import SCHEME, BIND, CONFIG, BIND_FIELDS
from .services.commission_schemes import (
    create_scheme,
    normalize_rule,
    current_members,
    choose_scheme,
)


class SchemeList(BusinessListView):
    resource_code = SCHEME
    writable_fields = required_fields = CONFIG
    def present(self, row):
        # 统一字段投影只接受标量；规则先作为 JSON 文本投影，仅明文结果恢复结构。
        item = self.policy.project(SCHEME, "view", row, {
            "id": row.pk, "plan_name": row.plan.name, "basis": row.basis,
            "rule": json.dumps(row.rule), "manual_adjustment": row.manual_adjustment,
        })
        if "rule" in item and item["rule"] != "***":
            item["rule"] = json.loads(item["rule"])
        return item

    def queryset(self):
        return CommissionScheme.objects.select_related("plan")

    def create(self, context, data):
        check_target(context, SCHEME, None, data)
        rule = normalize_rule(data["rule"])
        if rule["kind"] == "POSITION":
            related(
                context,
                "hr.position",
                Position.objects.filter(is_active=True),
                pk=positive_id(rule["position_id"]),
            )
        return create_scheme(
            data, context.current_user().pk, self.request.headers.get("Idempotency-Key")
        )


def readable_scheme(context, pk):
    scheme = related(
        context, SCHEME, CommissionScheme.objects.all(), pk=positive_id(pk)
    )
    states = context.read_fields(SCHEME, "view", scheme)
    if any(states.get(key) != "PLAIN" for key in ("id", "plan_name", "basis", "rule")):
        raise PolicyDenied("field")
    return scheme


def visible_members(context, project):
    members = current_members(project)
    scoped = context.scope("pm.member", "view").filter(members)
    project_fields = context.read_fields("pm.project", "view", project)
    try:
        rooms = set(
            context.scope("pm.project_room", "view")
            .filter(ProjectRoom.objects.filter(project=project))
            .values_list("pk", flat=True)
        )
    except PolicyDenied:
        rooms = set()
    visible = set()
    for member in scoped:
        fields = context.read_fields("pm.member", "view", member)
        if any(
            fields.get(key) != "PLAIN" for key in ("employee_id", "project_room_id")
        ):
            continue
        if member.project_room_id and member.project_room_id not in rooms:
            continue
        source = {"PROJECT_LEAD": "leader_id", "HOST": "host_ids"}.get(member.role_code)
        if (
            not member.project_room_id
            and source
            and project_fields.get(source) != "PLAIN"
        ):
            continue
        visible.add(member.employee_id)
    return visible


class SchemeBindings(BusinessListView):
    resource_code = BIND
    required_fields = ("scheme_id", "audience")
    writable_fields = (*required_fields, "employee_id")

    def project(self, context):
        return related(
            context, "pm.project", Project.objects.all(), pk=self.kwargs["pk"]
        )

    def get(self, request, pk):
        validate_query(request)
        project = self.project(self.policy)
        scope = self.policy.scope(BIND, "view")
        options = []
        scheme_ids = (
            self.policy.scope(SCHEME, "view")
            .filter(CommissionScheme.objects.all())
            .values("pk")
        )
        for option in (
            scope.filter(
                ProjectSchemeOption.objects.filter(
                    project=project, scheme_id__in=scheme_ids
                )
            )
            .select_related("scheme__plan")
            .order_by("pk")
        ):
            row = self.policy.project(
                BIND, "view", option, {"id": option.pk, "scheme_id": option.scheme_id}
            )
            item = self.policy.project(
                SCHEME,
                "view",
                option.scheme,
                {"plan_name": option.scheme.plan.name, "id": option.scheme_id},
            )
            if row.get("scheme_id") == item.get("id") == option.scheme_id and item.get(
                "plan_name"
            ):
                options.append(
                    {"scheme_id": option.scheme_id, "plan_name": item["plan_name"]}
                )
        visible_links = scope.filter(
            ProjectSchemeOption.objects.filter(
                project=project, scheme_id__in=[o["scheme_id"] for o in options]
            )
        )
        choices = []
        try:
            valid_ids = visible_members(self.policy, project)
        except PolicyDenied:
            valid_ids = set()
        for choice in PersonalSchemeChoice.objects.filter(
            project=project, option__in=visible_links, employee_id__in=valid_ids
        ).select_related("option__project"):
            if (
                self.policy.read_fields(BIND, "view", choice.option).get("employee_id")
                == "PLAIN"
            ):
                choices.append(
                    {
                        "scheme_id": choice.option.scheme_id,
                        "employee_id": choice.employee_id,
                    }
                )
        try:
            target = self.policy.require_create(
                BIND, {"ownership": Ownership(department_id=project.department_id)}
            )
            fields = self.policy.object_write_fields(
                BIND, "create", target, BIND_FIELDS
            )
        except PolicyDenied:
            fields = []
        return Response(
            {"options": options, "choices": choices, "write_fields": fields}
        )

    def post(self, request, pk):
        return super().post(request)

    def create(self, context, data):
        project = self.project(context)
        Project.objects.select_for_update().get(pk=project.pk)
        check_target(
            context, BIND, project.department_id, {**data, "project_id": project.pk}
        )
        scheme = readable_scheme(context, data["scheme_id"])
        audience = data["audience"]
        if audience not in ("PROJECT", "PERSON", "ALL") or ("employee_id" in data) != (
            audience == "PERSON"
        ):
            raise ValidationError("请选择有效的绑定范围。")
        employees = set()
        if audience != "PROJECT":
            # 批量操作同样要求可写员工字段，部分可见时整批拒绝。
            check_target(
                context, BIND, project.department_id, dict.fromkeys(BIND_FIELDS)
            )
            visible = visible_members(context, project)
            if audience == "PERSON":
                employee = positive_id(data["employee_id"])
                if employee not in visible:
                    raise PolicyDenied()
                employees = {employee}
            else:
                employees = set(
                    current_members(project).values_list("employee_id", flat=True)
                )
                if not employees:
                    raise ValidationError("项目还没有当前成员。")
                if employees - visible:
                    raise PolicyDenied()
        return choose_scheme(project, scheme, employees, context.current_user().pk)


urlpatterns = [
    path("performance-schemes/", SchemeList.as_view()),
    path("scheme-bindings/<int:pk>/", SchemeBindings.as_view()),
]
