"""HR 创建方案与项目软关联的正式入口。项目和来源方案分别执行授权。"""

import json

from django.core.exceptions import ValidationError
from django.urls import path
from rest_framework.response import Response
from apps.pm.models import Project, ProjectRoom
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.declarations import Ownership
from apps.infra.api.pagination import APIPagination, validate_query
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


LINK_FIELDS = ("project_id", "scheme_id", "audience")


def scheme_details(policy, row):
    """列表与保存后的回读采用同一字段投影，仅将可读规则恢复为结构。"""
    item = policy.project(SCHEME, "view", row, {
        "id": row.pk, "plan_name": row.plan.name, "basis": row.basis,
        "rule": json.dumps(row.rule), "manual_adjustment": row.manual_adjustment,
    })
    if "rule" in item and item["rule"] != "***":
        item["rule"] = json.loads(item["rule"])
    return item


def can_choose_project(policy):
    """入口提示反映办理所需的来源及目标权限，具体项目在候选和提交时复核。"""
    try:
        policy.require_query_fields(SCHEME, "view", ("id", "plan_name", "basis", "rule"))
        policy.require_action("pm.project", "view")
        policy.require_action(BIND, "view")
        caps = policy.create_capabilities(BIND, LINK_FIELDS)
        return caps["can_create"] and set(LINK_FIELDS).issubset(caps["create_fields"])
    except PolicyDenied:
        return False


def binding_write_fields(policy, department_id):
    try:
        target = policy.require_create(BIND, {"ownership": Ownership(department_id=department_id)})
        return policy.object_write_fields(BIND, "create", target, BIND_FIELDS)
    except PolicyDenied:
        return []


class SchemeList(BusinessListView):
    resource_code = SCHEME
    writable_fields = required_fields = CONFIG

    def get(self, request):
        result = super().get(request)
        result.data["capabilities"]["can_choose_project"] = can_choose_project(self.policy)
        return result

    def created_headers(self, context, record):
        # 幂等重送也返回同一条记录的位置；仅可写账号保持原有的空响应。
        try:
            context.require_object(SCHEME, "view", record)
        except PolicyDenied:
            return {}
        return {"Location": f"/api/hr/performance-schemes/{record.pk}/"}

    def present(self, row):
        return scheme_details(self.policy, row)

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


class SchemeDetail(ResourceAPIView):
    resource_code = SCHEME
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        scheme = related(self.policy, SCHEME, CommissionScheme.objects.select_related("plan"), pk=pk)
        return Response(scheme_details(self.policy, scheme), headers={"Cache-Control": "private, no-store"})


class SchemeProjectOptions(ResourceAPIView):
    """HR 选项目时只返回可辨认、可办理软关联的项目；无需开放项目管理菜单。"""
    resource_code = BIND
    action_map = {"get": "view"}

    def get(self, request):
        policy = self.policy
        if not can_choose_project(policy):
            raise PolicyDenied("field")
        names = policy.departments_with_access("pm.project", "view", plain_fields=("name",))
        bindings = policy.departments_with_access(BIND, "view", plain_fields=("scheme_id",))
        projects = policy.scope("pm.project", "view").filter(Project.objects.filter(
            department_id__in=names.values("id"),
        )).filter(department_id__in=bindings.values("id"))
        # 同一部门只校验一次目标的完整写权，先裁剪再分页，避免越权项目进入计数。
        departments = projects.order_by().values_list("department_id", flat=True).distinct()
        allowed = [pk for pk in departments if set(LINK_FIELDS).issubset(binding_write_fields(policy, pk))]
        pagination = APIPagination()
        page = pagination.paginate_queryset(projects.filter(department_id__in=allowed).order_by("name", "pk"), request)
        items = [policy.project("pm.project", "view", project, {
            "id": project.pk, "name": project.name, "project_code": project.project_code,
        }) for project in page]
        result = pagination.get_paginated_response(items)
        result["Cache-Control"] = "private, no-store"
        return result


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
        fields = binding_write_fields(self.policy, project.department_id)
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
    path("performance-schemes/project-options/", SchemeProjectOptions.as_view()),
    path("performance-schemes/<int:pk>/", SchemeDetail.as_view()),
    path("scheme-bindings/<int:pk>/", SchemeBindings.as_view()),
]
