"""按同一业务日和项目关联展示项目经理分管的项目，以及各项目当日的负责人（PM）。"""

from django.db.models import Q
from django.urls import path
from django.utils import timezone
from apps.hr.workbench_actions import roster_rows
from apps.infra.api.pagination import APIPagination
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import Project, ProjectMember
from .services.management_team import LEAD, MANAGER
from .workbench_params import day
from .workbench_specs import specs

FIELDS = ("id", "project_id", "employee_id", "role_code", "project_room_id", "valid_from", "valid_to")


def management_visible(policy, project):
    try:
        states = policy.read_fields("pm.member", "view", Ownership(department_id=project.department_id))
    except PolicyDenied:
        return False
    return all(states.get(key) == "PLAIN" for key in FIELDS)


class ManagementPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "effective_on")


def employee_names(policy, ids):
    """姓名经过花名册字段与任用范围授权，有成员编号权的读者亦可只核对编号。"""
    names = {}
    for state in ("current", "left"):
        try:
            scoped = policy.scope("hr.employee", "view").filter(
                roster_rows(state).filter(employment__employee_id__in=ids)
            )
            for job in scoped:
                data = policy.project(
                    "hr.employee",
                    "view",
                    job,
                    {"employee_id": job.employment.employee_id, "full_name": job.employment.employee.full_name},
                )
                if type(data.get("employee_id")) is int and data.get("full_name"):
                    names[data["employee_id"]] = data["full_name"]
        except PolicyDenied:
            break
    return names


class ProjectManagement(ResourceAPIView):
    resource_code = "pm.project"
    action_map = {"get": "view"}

    def get(self, request, pk):
        policy = self.policy
        project = related(policy, "pm.project", Project.objects.all(), pk=pk)
        if not management_visible(policy, project):
            raise PolicyDenied("field")
        effective = (
            day(request.query_params["effective_on"])
            if "effective_on" in request.query_params
            else timezone.localdate()
        )
        # 每个项目分别校验记录与字段范围，避免从分管项目数推断无权查看的项目。
        departments = policy.departments_with_access("pm.member", "view", plain_fields=FIELDS)
        projects = policy.scope("pm.project", "view").filter(
            Project.objects.filter(department_id__in=departments)
        )
        roles = ProjectMember.objects.filter(
            project_room__isnull=True, status_code="CONFIRMED", valid_from__lte=effective
        ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=effective))
        manager = roles.filter(project=project, role_code=MANAGER).first()
        managed = (
            projects.filter(
                pk__in=roles.filter(role_code=MANAGER, employee_id=manager.employee_id).values("project_id")
            )
            if manager
            else projects.none()
        )
        pager = ManagementPagination()
        page = pager.paginate_queryset(managed.order_by("project_code", "pk"), request)
        by_id = {p.pk: p for p in [project, *page]}
        permitted = set(
            policy.departments_with_access("pm.project", "view", plain_fields=("leader_id",))
            .filter(pk__in={p.department_id for p in by_id.values()})
            .values_list("pk", flat=True)
        )
        leads = dict(
            roles.filter(
                role_code=LEAD, project_id__in=by_id, project__department_id__in=permitted
            ).values_list("project_id", "employee_id")
        )
        ids = set(leads.values())
        if manager:
            ids.add(manager.employee_id)
        names = employee_names(policy, ids) if ids else {}

        def person(employee):
            return (
                {"employee_id": employee, **({"name": names[employee]} if employee in names else {})}
                if employee
                else None
            )

        def describe(p):
            data = policy.project(
                "pm.project", "view", p, {"id": p.pk, "name": p.name, "project_code": p.project_code}
            )
            if p.department_id in permitted:
                data["lead"] = person(leads.get(p.pk))
            return data

        result = pager.get_paginated_response([describe(p) for p in page])
        changes = []
        today = timezone.localdate()
        can_manage = effective == today and project.status_code == Project.Status.ONGOING
        if manager and can_manage:
            changes = command_projection(policy, "pm.member", manager, specs("member"))["actions"]
        result.data.update(
            today=today,
            can_manage=can_manage,
            effective_on=effective,
            project=describe(project),
            manager=person(manager.employee_id) if manager else None,
            manager_member_id=manager.pk if manager else None,
            actions=changes,
        )
        result["Cache-Control"] = "private, no-store"
        return result


urlpatterns = [path("projects/<int:pk>/management/", ProjectManagement.as_view())]
