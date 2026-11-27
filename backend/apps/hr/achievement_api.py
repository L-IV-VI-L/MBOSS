"""项目人员业绩查询。按来源授权和业务月份读事实，岗位筛选保留项目内名次。"""
from calendar import monthrange
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.pm.models import ConfirmationStatus, LiveParticipant, PerformanceAttribution, Project, ProjectMember
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .achievement_declaration import RESOURCE
from .models import Assignment, AttendanceMonth, Position, RecordStatus
from .monthly_roi_api import month_value
from .roster_filters import integer, readable
from .roster_projects import require_project_fields, visible_members
from .services.achievement_sources import with_achievement_history
from .services.project_achievements import (
    apply_live_sources, apply_payroll_attendance, current_attendance, project_groups, rank_hosts,
)


class MonthProjectPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "project_id")


class ReportPagination(MonthProjectPagination):
    allowed_query_params = (*MonthProjectPagination.allowed_query_params, "position_id", "position_name")


def projects_for_report(policy):
    """名称、人员及历史生效信息均应具备查询权。品牌范围同时受报表和原项目控制。"""
    policy.require_query_fields(RESOURCE,"view",("project_name","employee_name","roles"))
    policy.require_query_fields("hr.employee","view",("employee_id","full_name","hired_on","left_on","effective_on"))
    require_project_fields(policy)
    projects = policy.scope(RESOURCE,"view").filter(Project.objects.all())
    return policy.scope("pm.project","view").filter(projects)


def allowed_projects(policy, projects, sources):
    """来源均归属于同一项目部门；每个来源动作及其所需明文字段分别求交。"""
    try:
        for resource, fields in sources.items():
            depts = policy.departments_with_access(resource, "view", plain_fields=fields)
            projects = projects.filter(department_id__in=depts)
    except PolicyDenied:
        return projects.none()
    return projects


def can_filter_position(policy):
    return (can_filter_position_name(policy) and readable(policy, "hr.employee", "position_id")
            and readable(policy, "hr.position", "id", "name"))


def can_filter_position_name(policy):
    """任职名称来自 HR 任职记录，匹配前须在授权范围内能明文查询两个来源字段。"""
    return readable(policy, RESOURCE, "positions") and readable(policy, "hr.employee", "position_name")


def report_scope(policy, params):
    """两类接口采用同一个业务月和获准的项目范围。"""
    start = month_value(params.get("period_month"))
    if start.year == 9999 and start.month == 12:
        raise ValidationError("超出业务月份范围。")
    projects = projects_for_report(policy)
    if "project_id" in params:
        project = related(policy, RESOURCE, projects, pk=integer(params["project_id"], identifier=True))
        projects = projects.filter(pk=project.pk)
    return projects, start, start + timedelta(days=monthrange(start.year, start.month)[1])


class ReportOptions(ResourceAPIView):
    resource_code, action_map = RESOURCE, {"get":"view"}

    @report_snapshot()
    def get(self, request, kind):
        if kind == "position-names":
            pagination = MonthProjectPagination()
            validate_query(request, pagination.allowed_query_params)
            if not can_filter_position_name(self.policy):
                raise PolicyDenied("field")
            projects, start, end = report_scope(self.policy, request.query_params)
            groups, _ = report_members(self.policy, projects, start, end)
            names = sorted({name for row in groups.values() for name in row["position_names"]})
            result = pagination.get_paginated_response(pagination.paginate_queryset(names, request))
            result["Cache-Control"] = "private, no-store"
            return result
        projects = projects_for_report(self.policy)
        pagination = APIPagination()
        if kind == "projects":
            rows = projects
        elif kind == "positions" and can_filter_position(self.policy):
            rows = self.policy.scope("hr.position","view").filter(Position.objects.all())
        else:
            raise PolicyDenied("field")
        page = pagination.paginate_queryset(rows.order_by("name","pk").values("id","name"),request)
        result = pagination.get_paginated_response(page)
        result.data["can_filter_position"] = can_filter_position(self.policy)
        result.data["can_filter_position_name"] = can_filter_position_name(self.policy)
        return result


def report_members(policy, projects, start, end):
    """岗位候选和业绩行采用同一份任职与成员有效期间，候选查询无需读取个人业绩。"""
    members = ProjectMember.objects.filter(project__in=projects, status_code=ConfirmationStatus.CONFIRMED,
        valid_from__lt=end, project__starts_on__lt=end).filter(Q(valid_to__isnull=True)|Q(valid_to__gt=start),
        Q(project__ends_on__isnull=True)|Q(project__ends_on__gte=start)).exclude(
            project__status_code=Project.Status.ENDED,project__ends_on__isnull=True)
    members = list(visible_members(policy,members).select_related("project","project_room"))
    assignments = Assignment.objects.filter(employment__employee_id__in={m.employee_id for m in members},
        status_code=RecordStatus.CONFIRMED,employment__status_code=RecordStatus.CONFIRMED,valid_from__lt=end
    ).filter(Q(valid_to__gt=start)|Q(valid_to__isnull=True))
    assignments = policy.scope("hr.employee","view").filter(assignments).select_related("employment__employee")
    return project_groups(members, assignments, start, end)


def collect_report(policy, projects, start, end):
    """一个月的名单、参与、归因与计薪出勤均批量读取，区间结束日不计入。"""
    groups, periods = report_members(policy, projects, start, end)
    if not groups:
        return []

    live_projects = allowed_projects(policy,projects,{
        "pm.live_session":("project_room_id","business_date","status_code"),
        "pm.participant":("session_id","member_id","employee_id","role_code","joined_at","left_at","status_code"),
        "pm.project_room":("id","project_id","valid_from","valid_to")})
    live_ids = set(live_projects.values_list("pk",flat=True))
    gsv_projects = allowed_projects(policy,live_projects,{
        "pm.attribution":("participant_id","session_metric_id","personal_gsv","status_code"),
        "pm.live_interval":("session_id","interval_start_at","interval_end_at","status_code")})
    gsv_ids = set(gsv_projects.values_list("pk",flat=True))
    roi_ids = set(allowed_projects(policy,gsv_projects,{"pm.attribution":("personal_ad_spend",),
                          "pm.live_interval":("ad_spend",)}).values_list("pk",flat=True))
    facts = with_current_live_participants(LiveParticipant.objects.filter(member_id__in=list(periods),
        session__project_room__project_id__in=live_ids,session__business_date__gte=start,session__business_date__lt=end,
        left_at__isnull=False)).select_related("session__project_room")
    sources = PerformanceAttribution.objects.filter(live_participant__session__project_room__project_id__in=gsv_ids)
    apply_live_sources(groups,periods,with_achievement_history(facts),sources if gsv_ids else None)
    if readable(policy,"hr.attendance_month","employee_no","assignment_id","period_month","credited_units","unit_code","status_code"):
        jobs = {job for row in groups.values() if not row["host"] for job in row["jobs"]}
        attendance = policy.scope("hr.attendance_month","view").filter(AttendanceMonth.objects.filter(employment_id__in=jobs))
        apply_payroll_attendance(groups,current_attendance(attendance,start))
    # 授权不足或没有来源时不输出数值，也不据此排序或排名。
    for row in groups.values():
        brand = row["project_id"]
        if row["host"] and brand not in live_ids:
            row.pop("attendance",None)
        if brand in gsv_ids:
            row.setdefault("personal_gsv",None)
        else:
            row.pop("personal_gsv",None)
        if brand in roi_ids:
            row.setdefault("roi",None)
        else:
            row.pop("roi",None)
    rank_hosts(groups.values())
    return list(groups.values())


class ProjectAchievements(ResourceAPIView):
    resource_code, action_map = RESOURCE, {"get":"view"}

    @report_snapshot()
    def get(self, request):
        policy = self.policy
        validate_query(request,ReportPagination.allowed_query_params)
        params = request.query_params
        projects, start, end = report_scope(policy, params)
        position_name = params.get("position_name")
        if position_name is not None:
            if not can_filter_position_name(policy):
                raise PolicyDenied("field")
            if "position_id" in params or not position_name.strip() or len(position_name) > 64:
                raise ValidationError("请选择一种岗位条件，并填写有效的任职名称。")
        position = None
        if "position_id" in params:
            if not can_filter_position(policy):
                raise PolicyDenied("field")
            position = related(policy,"hr.position",Position.objects.all(),pk=integer(params["position_id"],identifier=True))
        rows = collect_report(policy,projects,start,end)
        if position:
            rows = [r for r in rows if position.pk in r["position_ids"]]
        elif position_name is not None:
            rows = [r for r in rows if position_name in r["position_names"]]
        ranked_projects = set(allowed_projects(policy,projects,{RESOURCE:("personal_gsv","rank")}).values_list("pk",flat=True))
        def order(row):
            # 不用受限名次排列人员。项目有排名明文授权时并列者再按姓名、身份稳定排序。
            rank = row.get("rank") if row["project_id"] in ranked_projects else None
            return row["project_name"],row["project_id"],rank is None,rank or 0,row["employee_name"],row["employee_id"],not row["host"]
        rows.sort(key=order)
        pagination = ReportPagination()
        page = pagination.paginate_queryset(rows,request)
        show_positions = readable(policy,"hr.employee","position_name")
        items = []
        for row in page:
            project = row["project"]
            values = {"id":project.pk,"project_name":row["project_name"],"employee_name":row["employee_name"],
                      "roles":"、".join(sorted(row["roles"]))}
            if show_positions:
                values["positions"]="、".join(sorted(row["position_names"]))
            for key in ("personal_gsv","roi","attendance","rank"):
                if key in row:
                    values[key]=row[key]
            # 名次本身可透露业绩顺序，因此读取名次也需此项目的个人 GSV 明文权限。
            if policy.read_fields(RESOURCE,"view",project).get("personal_gsv")!="PLAIN":
                values.pop("rank",None)
                values.pop("roi",None)
            items.append(policy.project(RESOURCE,"view",project,values))
        return pagination.get_paginated_response(items)
