"""项目经营异常的列表、来源选择、原单与独立岗位办理接口。"""
from functools import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import path
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .exception_declaration import COMMAND_FIELDS, CREATE_FIELDS, RESOURCE
from .models import Project, ProjectException
from .services.exception_sources import (active_members, can_read, member_label, month_value, project_for,
    selectable_members, source_for, source_info, source_label, source_month, sources_for_month, verification_options)
from .services.project_exceptions import LINKS, allowed, can_create_in_department, discover, transition
from .workbench_params import request_key


def query_id(value):
    if not value or not value.isascii() or not value.isdigit() or len(value) > 19:
        raise ValidationError("请选择有效的编号。")
    return positive_id(int(value))


def rows():
    return ProjectException.objects.select_related(*LINKS)


def project_label(policy, issue):
    if can_read(policy, "pm.project", issue.project, ("name",)):
        return issue.project.name
    return None


def present(policy, issue):
    source = issue.source
    info = source_info(policy, issue.project, source)
    data = {"id": issue.pk, "project_id": issue.project_id, "project_name": project_label(policy, issue),
            "month": issue.month.strftime("%Y-%m"), "source_type": source_label(source)["type"],
            "source_id": source.pk if info else None, "source_label": info["label"] if info else None,
            "title": issue.title, "description": issue.description, "status": issue.status,
            "revision": issue.revision, "due_on": issue.due_on, "assignee_id": issue.assignee_id,
            "assignee_label": member_label(policy, issue.assignee) if issue.assignee_id else None}
    result = policy.project(RESOURCE, "view", issue, data)
    # 展示衍生标签必须同时获准查看对应的关联字段；源链接始终重验原单。
    if not all(result.get(key) for key in ("source_type", "source_id")):
        result.pop("source_label", None)
    if result.get("assignee_id") is None:
        result.pop("assignee_label", None)
    if not result.get("project_id"):
        result.pop("project_name", None)
    result["actions"] = [key for key in COMMAND_FIELDS if allowed(policy, issue, key)]
    return result


def event_values(policy, issue, event):
    verification = event.verification_shift
    info = source_info(policy, issue.project, verification) if verification else None
    values = {"action": event.action, "note": event.note, "evidence": event.evidence,
        "revision": event.revision, "decision": event.action if event.action in ("CLOSE", "RETURN") else None,
        "actor": event.actor.audit_label, "created_at": event.created_at, "due_on": event.due_on,
        "assignee_id": event.assignee_id, "assignee_label": member_label(policy, event.assignee) if event.assignee_id else None,
        "verification_shift_id": verification.pk if info else None,
        "verification_shift_label": info["label"] if info else None}
    result = policy.project(RESOURCE, "view", issue, values)
    if result.get("assignee_id") is None:
        result.pop("assignee_label", None)
    if not result.get("verification_shift_id"):
        result.pop("verification_shift_label", None)
    # 发现说明和复盘决定同时受各自原始字段控制。
    if event.action == "CREATE" and not can_read(policy, RESOURCE, issue, ("description",)):
        result.pop("note", None)
    if event.action == "CREATE" and (not can_read(policy, RESOURCE, issue, ("source_type", "source_id", "source_label"))
                                    or not source_info(policy, issue.project, issue.source)):
        result.pop("evidence", None)
    if ("action" in result and event.action in ("CLOSE", "RETURN")
            and not can_read(policy, RESOURCE, issue, ("decision",))):
        result["action"] = "REVIEW"
    return result


class ExceptionPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "project_id", "month", "status", "source_type", "source_id")


class ExceptionList(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view", "post": "create"}

    @projected_list
    def get(self, request):
        policy = self.policy
        query = policy.scope(RESOURCE, "view").filter(rows()).order_by("-pk")
        filters = {}
        available_filters = []
        for key in ("project_id", "status", "month"):
            try:
                policy.require_query_fields(RESOURCE, "view", (key,))
                available_filters.append(key)
            except PolicyDenied:
                if key in request.query_params:
                    raise
            if key in request.query_params:
                value = request.query_params[key]
                if key == "project_id":
                    value = query_id(value)
                elif key == "month":
                    value = month_value(value)
                elif value not in ProjectException.Status.values:
                    raise ValidationError("请选择有效的异常状态。")
                filters[key] = value
        # 原单上的“跟进”链接只按同时可读的编号、类型和原单查询，不扩大到同项目其他异常。
        source_fields = ("source_type", "source_id")
        try:
            policy.require_query_fields(RESOURCE, "view", source_fields)
            available_filters.extend(source_fields)
        except PolicyDenied:
            if set(source_fields) & request.query_params.keys():
                raise
        if set(source_fields) & request.query_params.keys():
            if not {*source_fields, "month", "project_id"} <= request.query_params.keys():
                raise ValidationError("请同时核对项目、归属月和原单。")
            project = project_for(policy, filters["project_id"])
            kind = request.query_params["source_type"]
            source = source_for(policy, project, kind, query_id(request.query_params["source_id"]))
            if source_month(source) != filters["month"]:
                raise ValidationError("项目原单不在所选月份。")
            filters[{"SHIFT": "shift_id", "HEALTH": "health_id", "RECEIPT": "receipt_id"}[kind]] = source.pk
        pager = ExceptionPagination()
        page = pager.paginate_queryset(query.filter(**filters), request)
        response = pager.get_paginated_response([present(policy, issue) for issue in page])
        response.data["capabilities"] = policy.create_capabilities(RESOURCE, CREATE_FIELDS)
        response.data["filter_fields"] = available_filters
        return response

    def post(self, request):
        validate_query(request)
        if not isinstance(request.data, dict) or set(request.data) != set(CREATE_FIELDS):
            raise ValidationError("请核对登记字段。")
        key = request_key(request, RESOURCE + ".create")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            issue = discover(policy, dict(request.data), key)
            record_change(actor=policy.current_user(), resource=RESOURCE + ".action.create", action="policy.write", target=issue)
            return write_response(policy, issue)


def write_response(policy, issue):
    return Response(policy.project(RESOURCE, "view", issue,
                                  {"id": issue.pk, "revision": issue.revision, "status": str(issue.status)}))


class ExceptionDetail(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        issue = related(self.policy, RESOURCE, rows(), pk=pk)
        data = present(self.policy, issue)
        events = issue.events.select_related("actor", "assignee__employee", "verification_shift__project_version",
                                             "verification_shift__project_room__project").order_by("revision")
        data["events"] = [projected for event in events if (projected := event_values(self.policy, issue, event))]
        return Response(data)


class ExceptionOptions(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @projected_list
    def get(self, request):
        validate_query(request, ("project_id", "month", "exception_id"))
        policy = self.policy
        result = {"projects": [], "sources": [], "assignees": [], "verification_shifts": []}
        if "exception_id" in request.query_params:
            issue = related(policy, RESOURCE, rows(), pk=query_id(request.query_params["exception_id"]))
            if allowed(policy, issue, "assign"):
                options = selectable_members(policy, issue)
                result["assignees"] = [{"id": pk, "label": pair[1]} for pk, pair in options.items()]
            for action in ("review", "feedback"):
                if allowed(policy, issue, action):
                    try:
                        policy.require_write_fields(RESOURCE, action, issue, ("verification_shift_id",))
                    except PolicyDenied:
                        continue
                    result["verification_shifts"] = verification_options(policy, issue)
            return Response(result)

        try:
            projects = policy.scope("pm.project", "view").filter(Project.objects.all()).order_by("project_code")
        except PolicyDenied:
            return Response(result)
        permissions = {}
        # 同部门项目的权限相同，成员任期一次查询，避免为每个品牌重复解析相同角色清单。
        lead_projects = set(active_members().filter(employee__account=policy.current_user(), project_room__isnull=True,
            role_code__in=("PROJECT_LEAD", "MANAGER")).values_list("project_id", flat=True))
        dept_access = {}

        @cache
        def authorized_department(department_id):
            return can_create_in_department(policy, department_id)

        for project in projects:
            if project.department_id not in dept_access:
                target = Ownership(department_id=project.department_id)
                dept_access[project.department_id] = (
                    can_read(policy, RESOURCE, target, ("project_id", "project_name"))
                    and can_read(policy, "pm.project", project, ("id", "name")),
                    authorized_department(project.department_id))
            visible, can_create = dept_access[project.department_id]
            if visible:
                permissions[project.pk] = can_create and project.pk in lead_projects
                result["projects"].append({"id": project.pk, "name": project.name, "can_create": permissions[project.pk]})
        if "project_id" in request.query_params and "month" in request.query_params:
            pk = query_id(request.query_params["project_id"])
            month = month_value(request.query_params["month"])
            project = project_for(policy, pk)
            if permissions.get(pk):
                result["sources"] = sources_for_month(policy, project, month, authorized_department)
        return Response(result)


class ExceptionCommand(ResourceAPIView):
    resource_code = RESOURCE

    def post(self, request, pk):
        validate_query(request)
        required = set(COMMAND_FIELDS[self.action])
        optional = {"verification_shift_id"} if self.action in ("feedback", "review") else set()
        if not isinstance(request.data, dict) or not required <= request.data.keys() <= required | optional:
            raise ValidationError("请核对办理字段。")
        key = request_key(request, f"{RESOURCE}.{pk}.{self.action}")
        with transaction.atomic(), control_transaction():
            policy = for_user(request.user)
            issue = transition(policy, pk, self.action, dict(request.data), key)
            record_change(actor=policy.current_user(), resource=f"{RESOURCE}.action.{self.action}",
                          action="policy.write", target=issue)
            return write_response(policy, issue)


urlpatterns = [
    path("project-exceptions/", ExceptionList.as_view()),
    path("project-exceptions/options/", ExceptionOptions.as_view()),
    path("project-exceptions/<int:pk>/", ExceptionDetail.as_view()),
    *[path(f"project-exceptions/<int:pk>/{action}/", ExceptionCommand.as_view(action_map={"post": action}))
      for action in COMMAND_FIELDS],
]
