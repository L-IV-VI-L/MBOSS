"""项目档案详情。每个关联区块沿用来源资源的范围和字段授权。"""
from django.urls import path
from django.db.models import Q
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.hr.roi_plan_declaration import REQUIRED, RESOURCE, WRITE_FIELDS
from apps.hr.services.roi_plans import room_plan_rows
from apps.hr.project_plan_declaration import REQUIRED as PAID_REQUIRED, RESOURCE as PAID_RESOURCE, WRITE as PAID_WRITE
from apps.hr.project_plan_api import projected as paid_projection
from apps.hr.services.project_role_plans import paid_rows
from apps.hr.workbench_actions import employee_names
from apps.hr.custom_commission_month_api import can_review_member, published_roles
from apps.hr.commission_scheme_api import binding_departments
from apps.infra.api.pagination import validate_query
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .declaration import MEMBER_WRITE, PROJECT_READ
from .project_management_api import management_visible
from .brand_statement_api import can_open as can_open_statement
from .role_month_basis_api import can_open as can_open_basis
from .income_plan_api import ProjectIncomePlan, can_read_plan
from .models import Client, LiveRoom, Project, ProjectMember, ProjectRoom
from .workbench_commands import visible_predicate
from .workbench_specs import specs


def visible(policy, resource, query):
    """相关模块关闭或没有读权时只省略该区块。"""
    try:
        return policy.scope(resource, "view").filter(query)
    except PolicyDenied as exc:
        if exc.reason not in {"module", "action"}:
            raise
        return query.none()


def writable(policy, resource, project, fields, required):
    """按钮只采用当前项目归属内实际获准的新增字段。"""
    try:
        target = policy.require_create(resource, {"ownership": Ownership(department_id=project.department_id)})
        allowed = policy.object_write_fields(resource, "create", target, fields)
        return allowed if set(required).issubset(allowed) else []
    except PolicyDenied:
        return []


def names(policy, resource, query):
    """仅通过可见的关联编号及来源名称拼接显示文本。"""
    values = {}
    for row in visible(policy, resource, query):
        data = policy.project(resource, "view", row, {"id": row.pk, "name": row.name})
        if data.get("id") == row.pk and "name" in data:
            values[row.pk] = data["name"]
    return values


def roster_room_links(policy, project):
    links = []
    for link in visible(policy, "pm.project_room", ProjectRoom.objects.select_related("project").filter(
            project=project, status_code="CONFIRMED")).order_by("pk"):
        data = policy.project("pm.project_room", "view", link, {key: getattr(link, key) for key in
            ("id", "project_id", "room_id", "valid_from", "valid_to")})
        if data.get("project_id") == project.pk:
            links.append(data)
    return links


def roster_relation_visible(member, project_fields, room_ids):
    if member.project_room_id is not None:
        return member.project_room_id in room_ids
    source = {"PROJECT_LEAD": "leader_id", "HOST": "host_ids"}.get(member.role_code)
    return not source or project_fields.get(source) == "PLAIN"


class ProjectDetail(ResourceAPIView):
    """读取建档名单、实际直播间成员及角色方案，数据均可回到各来源台账。"""
    resource_code = "pm.project"
    action_map = {"get": "view"}

    @projected_list
    def get(self, request, pk):
        validate_query(request)
        policy = self.policy
        project = related(policy, self.resource_code, Project.objects.all(), pk=pk)
        info = policy.project(self.resource_code, "view", project, {
            key: getattr(project, attr) for key, attr in PROJECT_READ.items()
        })
        # 展示建档时录入的目标和条款，两者各自保留原始版本。
        target = project.monthly_targets.filter(status_code="CONFIRMED").exclude(
            original_budget_payload__has_key="calendar_rule").order_by("pk").first()
        terms = project.terms_versions.filter(confirmed_at__isnull=False).order_by("revision_no", "pk").first()
        opening = {}
        if target:
            opening.update(target_month=target.period_month, target_gsv=target.target_gsv,
                           target_settlement=target.target_settlement, target_roi=target.target_roi)
        if terms:
            opening.update(base_service_fee=terms.base_service_fee, commission_rate=terms.commission_rate,
                           commission_amount=terms.commission_amount, commission_note=terms.commission_note)
        info.update(policy.project(self.resource_code, "view", project, opening))
        project_fields = policy.read_fields(self.resource_code, "view", project)
        for field, resource, model in (("client_id", "pm.client", Client), ("department_id", "hr.department", Department)):
            reference = info.get(field)
            if type(reference) is int:
                found = names(policy, resource, model.objects.filter(pk=reference))
                if reference in found:
                    info[field[:-3] + "_name"] = found[reference]

        links = roster_room_links(policy, project)
        room_names = names(policy, "pm.room", LiveRoom.objects.filter(pk__in=[
            row["room_id"] for row in links if type(row.get("room_id")) is int]))
        for row in links:
            if row.get("room_id") in room_names:
                row["room_name"] = room_names[row["room_id"]]
        room_ids = {row["id"] for row in links if type(row.get("id")) is int}

        members = []
        commission_roles = published_roles(project.pk)
        query = ProjectMember.objects.select_related("project").filter(project=project, status_code="CONFIRMED")
        for member in visible(policy, "pm.member", query).order_by("valid_from", "pk"):
            # 建档成员的关联由项目负责人/主播字段授权；实际房间关系还须可见对应绑定。
            if not roster_relation_visible(member, project_fields, room_ids):
                continue
            data = policy.project("pm.member", "view", member, {key: getattr(member, key) for key in ("id", *MEMBER_WRITE)})
            if "project_room_id" in data and data["project_room_id"] == member.project_room_id:
                # 自定义计提按成员的实际项目角色校验权限，正式预览和确认再复验。
                if data.get("id") == member.pk and member.role_code in commission_roles and can_review_member(policy, member):
                    data["custom_month_review"] = True
                # 与直播间成员台账使用同一套行授权。项目建档名单不可从这里移除。
                if member.project_room_id and data.get("id") == member.pk:
                    states = policy.read_fields("pm.member", "view", member)
                    actions = command_projection(policy, "pm.member", member, {"end": specs("member")["end"]},
                        available=visible_predicate(policy, "pm.member", member, "member", states))
                    if "end" in actions["actions"]:
                        data["can_end"] = True
                members.append(data)
        employee_ids = {row["employee_id"] for row in members if type(row.get("employee_id")) is int}
        member_names = employee_names(policy, employee_ids) if employee_ids else {}
        for row in members:
            if row.get("employee_id") in member_names:
                row["employee_name"] = member_names[row["employee_id"]]

        plans = []
        plan_query = room_plan_rows().filter(project_room_id__in=room_ids)
        for binding in visible(policy, RESOURCE, plan_query).order_by("valid_from", "pk"):
            data = policy.project(RESOURCE, "view", binding, {
                "id": binding.pk, "project_room_id": binding.project_room_id, "role_code": binding.role_code,
                "plan_name": binding.plan.name, "plan_version_id": binding.plan_version_id,
                "valid_from": binding.valid_from, "valid_to": binding.valid_to,
                "status_code": "SUPERSEDED" if binding.is_replaced else binding.status_code})
            if data.get("project_room_id") == binding.project_room_id:
                plans.append(data)
        paid = []
        query = paid_rows().filter(Q(project=project) | Q(project_room_id__in=room_ids))
        for binding in visible(policy, PAID_RESOURCE, query).order_by("pk"):
            row = paid_projection(policy, binding)
            if row.get("project_id") == pk and "project_room_id" in row:
                paid.append(row)
        try:
            policy.require_query_fields("pm.monthly_target", "view", ("project_id",))
            policy.require_object("pm.monthly_target", "view", Ownership(department_id=project.department_id))
            budget_link = True
        except PolicyDenied:
            budget_link = False
        # 运营可有员工目录查询权而没有独立的人事菜单。
        try:
            policy.require_query_fields("hr.employee", "view", ("employee_id",))
            can_choose_employee = True
        except PolicyDenied:
            can_choose_employee = False
        return Response({"project": info, "rooms": links, "members": members, "plans": plans, "paid_plans": paid,
            "can_choose_employee": can_choose_employee,
            "scheme_binding_link": bool(binding_departments(policy, (project.department_id,))),
            "budget_link": budget_link, "income_plan_link": can_read_plan(project_fields),
            "brand_statement_link": can_open_statement(policy, project), "role_basis_link":can_open_basis(policy,project),
            "penalty_link": all(project_fields.get(key) == "PLAIN" for key in ("penalty_month", "project_penalty")),
            "sales_expense_link": all(project_fields.get(key) == "PLAIN" for key in ("expense_month", "sales_expense")),
            "health_link": all(project_fields.get(key) == "PLAIN" for key in ("health_request_id", "health_review_status")),
            "transfer_link": all(project_fields.get(key) == "PLAIN" for key in ("transfer_id","transfer_status")),
            "management_link": management_visible(policy, project),
            "paid_fields": writable(policy, PAID_RESOURCE, project, PAID_WRITE, PAID_REQUIRED),
            "member_fields": writable(policy, "pm.member", project, MEMBER_WRITE, ("employee_id", "role_code", "valid_from")),
            "plan_fields": writable(policy, RESOURCE, project, WRITE_FIELDS, REQUIRED)})


urlpatterns = [path("projects/<int:pk>/", ProjectDetail.as_view()),
               path("projects/<int:pk>/income-plan/", ProjectIncomePlan.as_view())]
