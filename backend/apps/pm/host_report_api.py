"""项目管理主播查询。报告及实际参播的范围求交后，先按员工分页，再汇总整段期间。"""
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response

from apps.hr.models import Assignment
from apps.hr.services.monthly_roi import coverage_attributions
from apps.hr.roster_filters import integer, readable
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .host_report_declaration import RESOURCE
from .host_work_type import GROUPS, REVIEW_FIELDS, VerifyHostWorkType, review_details, with_groups
from .models import PerformanceAttribution, SessionMetric
from .services.host_report import attach_jobs, current_hosts, host_rows, ranked_hosts
from .workbench_params import day


OPTIONAL = ("project_name", "department_name", "employee_name", "employment_type", "employment_group")
SOURCE = "pm.participant"


class HostPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "start_date", "end_date", "employee_id", "order", *OPTIONAL)


def can_rank(policy):
    return (readable(policy, RESOURCE, "personal_gmv", "hourly_gmv", "hourly_rank", "coverage")
            and readable(policy, "pm.attribution", "participant_id", "session_metric_id", "personal_gmv", "status_code")
            and readable(policy, "pm.live_interval", "interval_start_at", "interval_end_at", "status_code"))


def ranked_sources(policy, facts):
    metrics = policy.scope("pm.live_interval", "view").filter(SessionMetric.objects.all())
    records = policy.scope("pm.attribution", "view").filter(PerformanceAttribution.objects.all())
    return coverage_attributions(records.filter(live_participant_id__in=facts.order_by().values("pk"),
                                                session_metric_id__in=metrics.order_by().values("pk")))


def report_fields(policy):
    """每种可选条件须在整份查询可见范围具有明文权限，姓名和用工类型另查花名册。"""
    policy.require_query_fields(RESOURCE, "view", ("employee_id", "business_date", "live_hours"))
    policy.require_query_fields(SOURCE, "view", ("employee_id", "role_code", "session_id", "joined_at", "left_at", "status_code"))
    fields = {field for field in OPTIONAL if readable(policy, RESOURCE, field)}
    for field, source in (("employee_name", "full_name"), ("employment_type", "employment_type_code")):
        if field in fields and not readable(policy, "hr.employee", "employee_id", "hired_on", "left_on", "effective_on", source):
            fields.remove(field)
    if "employment_type" not in fields:
        fields.discard("employment_group")
    return fields


def selected_facts(policy, params, fields):
    if (set(OPTIONAL) & set(params)) - fields:
        raise PolicyDenied("field")
    today = timezone.localdate()
    start = day(params.get("start_date", today.replace(day=1).isoformat()))
    end = day(params.get("end_date", today.isoformat()))
    if end < start:
        raise ValidationError("结束业务日不能早于开始业务日。")
    facts = current_hosts(start, end)
    for resource in (RESOURCE, SOURCE):
        facts = policy.scope(resource, "view").filter(facts)
    if "employee_id" in params:
        facts = facts.filter(employee_id=integer(params["employee_id"], identifier=True))
    if fields.intersection(("employee_name", "employment_type")):
        jobs = policy.scope("hr.employee", "view").filter(Assignment.objects.all())
        facts = attach_jobs(facts, jobs, fields)
    if "employment_type" in params:
        if params["employment_type"] not in Assignment.EmploymentType.values:
            raise ValidationError("请选择有效的用工类型。")
        facts = facts.filter(report_employment_type=params["employment_type"])
    if "employment_group" in fields:
        facts = with_groups(facts)
        if "employment_group" in params:
            if params["employment_group"] not in GROUPS:
                raise ValidationError("请选择有效的全职、兼职或待核验归类。")
            facts = facts.filter(report_work_group=params["employment_group"])
    for field, lookup, maximum in (("project_name", "session__project_version__project_name_snapshot", 128),
                                   ("department_name", "session__project_version__department_name_snapshot", 64),
                                   ("employee_name", "report_employee_name", 64)):
        if field in params:
            value = params[field].strip()
            if not 1 <= len(value) <= maximum:
                raise ValidationError("请填写有效的查询名称。")
            facts = facts.filter(**{lookup + "__icontains": value})
    return facts


class HostReport(ResourceAPIView):
    """按员工列出其有权查询的参与段数和时长，每次响应的分页和汇总共用数据库快照。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, HostPagination.allowed_query_params)
        fields = report_fields(self.policy)
        facts = selected_facts(self.policy, request.query_params, fields)
        pagination = HostPagination()
        shown = fields | ({"segment_count"} if readable(self.policy, RESOURCE, "segment_count") else set())
        permitted = can_rank(self.policy)
        group_authorized = "employment_group" in fields
        review_authorized = group_authorized and readable(self.policy, RESOURCE, *REVIEW_FIELDS)
        def group_details(segments):
            details = {"employment_group":"、".join(GROUPS[code] for code in sorted({s.report_work_group for s in segments}))}
            if review_authorized:
                details["_review_segments"] = [s for s in segments if s.report_employment_type in ("PROBATION","INTERN")]
            return details
        extra = group_details if group_authorized else None
        order = request.query_params.get("order", "employee")
        if order == "hourly_gmv":
            if not permitted:
                raise PolicyDenied("field")
            selected_people = None
            if "employee_name" in request.query_params or "employee_id" in request.query_params:
                # 姓名和员工编号只用于定位；先保存可见命中人，再按完整参评范围计算原名次。
                selected_people = set(facts.order_by().values_list("employee_id", flat=True).distinct())
                cohort = request.query_params.copy()
                for key in ("employee_name", "employee_id"):
                    cohort.pop(key, None)
                facts = selected_facts(self.policy, cohort, fields)
            measured = ranked_hosts(facts, shown, ranked_sources(self.policy, facts), extra=extra)
            if selected_people is not None:
                measured = [(row, values) for row, values in measured if row.employee_id in selected_people]
            page_rows = pagination.paginate_queryset(measured, request)
        elif order == "employee":
            people = facts.order_by("employee_id").values_list("employee_id", flat=True).distinct()
            people = pagination.paginate_queryset(people, request)
            page_rows = host_rows(facts.filter(employee_id__in=people), shown, extra=extra)
        else:
            raise ValidationError("请选择有效的报表排序。")
        rows = []
        for anchor, values in page_rows:
            reviews = values.pop("_review_segments", None)
            if reviews is not None:
                values["work_type_evidence"] = True
            item = self.policy.project(RESOURCE, "view", anchor, values)
            if item.get("work_type_evidence") is True:
                item["work_type_evidence"] = review_details(self.policy, reviews)
            rows.append(item)
        response = pagination.get_paginated_response(rows)
        response.data["filter_fields"] = sorted(fields)
        response.data["can_rank"] = permitted
        response["Cache-Control"] = "private, no-store"
        return response


urlpatterns = [path("host-report/", HostReport.as_view()),
               path("host-report/participants/<int:pk>/verify-employment/", VerifyHostWorkType.as_view())]
