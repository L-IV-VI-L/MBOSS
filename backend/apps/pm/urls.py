"""项目工作区正式接口。使用服务端归属确认候选，调用已有的建档和排班事务。"""


from .business_identity import BusinessIdentityMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import include, path
from rest_framework.response import Response
from kit import money

from apps.rbac.api.business import projected_list
from apps.hr.commission_scheme_api import binding_departments
from apps.hr.urls import active_assignments, department
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.models import GrantField
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .declaration import (CLIENT_WRITE, MEMBER_WRITE, METRIC_FIELDS, PROJECT_READ, PROJECT_WRITE, READING_FIELDS, READING_MONEY,
                          READING_WRITE, RESULT_FIELDS, RESULT_HISTORY, ROOM_WRITE, SHIFT_REQUIRED, SHIFT_WRITE)
from .models import (Client, ConfirmationStatus, LiveRoom, MetricCapture, MonthlyMetric, MonthResult, Project,
                     ProjectMember, ProjectRoom, Shift)
from .services.catalog import create_live_room
from .services.metrics import confirm_metric_capture, record_metric_capture
from .close_api import urlpatterns as close_urls
from .month_workspace import urlpatterns as month_workspace_urls
from .labor_api import urlpatterns as labor_urls
from .services.month_results import _latest_confirmed, month_result_review_payload, month_result_source_reviews
from .services.monthly_metric_totals import filtered_metric_totals
from .services.operating_rollups import stale_rollup_session_ids
from .month_metric_filters import MetricPagination, filter_metrics, metric_filters
from .services.operations import monthly_refund_rate, record_project_member
from .services.projects import ProjectOpening, create_client, create_project
from .services.scheduling import create_shift, validate_new_shift_period
from .shift_candidates import ShiftConflictResponse, ShiftHostOptions, ShiftMemberBinding, planned_people
from .shift_location_api import ShiftProjectOptions, ShiftRoomOptions
from .shift_staffing_api import ShiftStaffingReview, staffing_statuses
from .shift_repeat_api import ShiftRepeat
from .role_month_basis_api import RoleBasis
from .shift_filters import ShiftPagination, filter_shifts, shift_filters, visible_rooms
from .workbench_params import day, instant, request_key, room_link
from .workbench_commands import PMList, annotated, command_routes


def employee(context, value):
    row = related(context, "hr.employee", active_assignments(), employment__employee_id=positive_id(value))
    if context.read_fields("hr.employee", "view", row)["employee_id"] != GrantField.ReadState.PLAIN:
        raise PolicyDenied("field")
    return row.employment.employee_id


class Clients(BusinessIdentityMixin, PMList):
    resource_code = "pm.client"
    writable_fields = CLIENT_WRITE
    required_fields = ("name",)
    read_fields = {key: key for key in ("id", "client_code", "name", "short_name", "status_code")}

    def queryset(self):
        return Client.objects.all()

    def create(self, context, data):
        check_target(context, self.resource_code, None, data)
        return create_client(**data, request_key=request_key(self.request, self.resource_code),
                             actor_id=context.current_user().pk)


class Rooms(BusinessIdentityMixin, PMList):
    resource_code = "pm.room"
    writable_fields = required_fields = ROOM_WRITE
    read_fields = {key: key for key in ("id", "room_code", "name", "is_active")}

    def queryset(self):
        return LiveRoom.objects.all()

    def create(self, context, data):
        check_target(context, self.resource_code, None, data)
        return create_live_room(**data, actor_id=context.current_user().pk)


class Projects(BusinessIdentityMixin, PMList):
    resource_code = "pm.project"
    writable_fields = PROJECT_WRITE
    required_fields = ("client_id", "department_id", "name", "starts_on", "room_ids", "leader_id", "host_ids",
                       "target_month", "target_gsv", "target_settlement", "target_roi", "base_service_fee")
    read_fields = PROJECT_READ
    room_fields = ("project_room_id", "employee_id", "role_code", "valid_from")

    def get(self, request):
        result = super().get(request)
        capabilities = result.data["capabilities"]
        if capabilities["can_create"]:
            # 建档权与成员写权分别计算，且只返回当前账号可查的有效部门。
            try:
                directory = self.policy.scope("hr.department", "view")
                projects = self.policy.departments_with_access(self.resource_code, "create")
                members = self.policy.departments_with_access("pm.member", "create", writable_fields=self.room_fields)
                ids = directory.filter(members.filter(is_active=True, pk__in=projects.values("pk")))
                dated = self.policy.departments_with_access("pm.member", "create",
                    writable_fields=(*self.room_fields, "valid_to"))
                capabilities["room_staff_departments"] = list(ids.values_list("pk", flat=True))
                capabilities["dated_staff_departments"] = list(ids.filter(pk__in=dated.values("pk")).values_list("pk", flat=True))
            except PolicyDenied:
                pass
        return result

    def post(self, request):
        # 组合提交的关联数据在 create 中独立鉴权，不把成员字段并入项目字段权限。
        self.writable_fields = (*PROJECT_WRITE, "room_staff")
        return super().post(request)

    def room_staff(self, context, dept_id, rows, data):
        if not isinstance(rows, list) or len(rows) > 200:
            raise ValidationError("请提交有效的直播间人员列表，单次最多分配 200 条。")
        if not rows:
            return ()
        fields = (*self.room_fields, "valid_to") if data.get("ends_on") else self.room_fields
        check_target(context, "pm.member", dept_id, dict.fromkeys(fields))
        staff = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"room_id", "employee_id", "role_code"}:
                raise ValidationError("直播间人员分配字段无效。")
            staff.append((positive_id(row["room_id"]), positive_id(row["employee_id"]), row["role_code"]))
        for eid in sorted({person for _, person, _ in staff} - set(data["host_ids"])):
            employee(context, eid)
        return tuple(staff)

    def queryset(self):
        return Project.objects.all()

    def prepare_page(self, rows):
        self.scheme_departments = binding_departments(self.policy, {row.department_id for row in rows})

    def present(self, row):
        result = super().present(row)
        if type(result.get("id")) is int and row.department_id in self.scheme_departments:
            result["scheme_binding_link"] = True
        return result

    def created_headers(self, context, record):
        """仅向有该项目读取权的建档人提供详情入口。"""
        try:
            states = context.read_fields(self.resource_code, "view", record)
        except PolicyDenied:
            return {}
        return {"Location": f"/api/pm/projects/{record.pk}/"} if states["id"] == "PLAIN" else {}

    def create(self, context, data):
        dept = department(context, data["department_id"])
        staff = data.pop("room_staff", [])
        check_target(context, self.resource_code, dept.pk, data)
        related(context, "pm.client", Client.objects.all(), pk=positive_id(data["client_id"]))
        for field, minimum, limit in (("room_ids", 1, 20), ("host_ids", 1, 5)):
            if not isinstance(data[field], list) or not minimum <= len(data[field]) <= limit:
                raise ValidationError("项目人员或直播间数量无效。")
        for rid in data["room_ids"]:
            related(context, "pm.room", LiveRoom.objects.all(), pk=positive_id(rid))
        employee(context, data["leader_id"])
        for eid in data["host_ids"]:
            employee(context, eid)
        data["starts_on"] = day(data["starts_on"])
        data["target_month"] = day(data["target_month"])
        if data.get("ends_on") is not None:
            data["ends_on"] = day(data["ends_on"])
        if "opening_status" in data:
            data["status_code"] = data.pop("opening_status")
        assignments = self.room_staff(context, dept.pk, staff, data)
        project = create_project(request_key=request_key(self.request, self.resource_code),
                                 opening=ProjectOpening(**data, room_staff=assignments), actor_id=context.current_user().pk)
        if assignments:
            # 批量写入只记条数，项目编号由建档事件记录，不能作为成员主键。
            record_change(actor=context.current_user(), resource="pm.member.action.create", action="policy.write",
                          count=len(assignments))
        return project


class ProjectRooms(BusinessIdentityMixin, PMList):
    resource_code = "pm.project_room"
    action_map = {"get": "view"}
    read_fields = {key: key for key in ("id", "project_id", "room_id", "valid_from", "valid_to", "status_code")}

    def queryset(self):
        return ProjectRoom.objects.select_related("project").filter(status_code=ConfirmationStatus.CONFIRMED)


class Members(BusinessIdentityMixin, PMList):
    resource_code = "pm.member"
    writable_fields = MEMBER_WRITE
    required_fields = ("employee_id", "role_code", "valid_from")
    read_fields = {key: key for key in ("id", "status_code", *MEMBER_WRITE)}

    def queryset(self):
        return ProjectMember.objects.select_related("project").filter(project_room__isnull=False)

    def create(self, context, data):
        if ("project_id" in data) == ("project_room_id" in data):
            raise ValidationError("请选择项目或项目直播间作为人员归属。")
        if "project_room_id" in data:
            project = room_link(context, data["project_room_id"]).project
        else:
            project = related(context, "pm.project", Project.objects.all(), pk=positive_id(data["project_id"]))
        check_target(context, self.resource_code, project.department_id, data)
        data["project_id"] = project.pk
        employee(context, data["employee_id"])
        data["valid_from"] = day(data["valid_from"])
        if data.get("valid_to") is not None:
            data["valid_to"] = day(data["valid_to"])
        return record_project_member(**data, actor_id=context.current_user().pk)


class Shifts(ShiftConflictResponse, BusinessIdentityMixin, PMList):
    resource_code = "pm.shift"
    pagination_class = ShiftPagination
    writable_fields = SHIFT_WRITE
    required_fields = SHIFT_REQUIRED
    read_fields = {key: key for key in ("id", "project_room_id", "shift_code", "business_date",
                                        "planned_start_at", "planned_end_at", "status_code", "pending_change_id")}
    read_fields["base_revision_no"] = "current_revision_no"

    def queryset(self):
        rows = annotated(Shift.objects.select_related("project_room__project", "project_version"), "shift")
        if hasattr(self, "permitted_filters"):
            return filter_shifts(self.policy, rows, self.request.query_params, self.permitted_filters)
        return rows

    def get(self, request):
        validate_query(request, ShiftPagination.allowed_query_params)
        self.permitted_filters = shift_filters(self.policy)
        response = super().get(request)
        response.data["filter_fields"] = self.permitted_filters
        return response

    def prepare_page(self, rows):
        self.staffing_statuses = staffing_statuses(self.policy, rows)
        self.project_names = {}
        if rows and "project_name" in getattr(self, "permitted_filters", ()):
            rooms = visible_rooms(self.policy).filter(pk__in={row.project_room_id for row in rows})
            self.project_names = dict(rooms.values_list("pk", "project__name"))

    def present(self, row):
        from .shift_operating_api import available
        result = super().present(row)
        if row.pk in self.staffing_statuses:
            result["staffing_status"] = self.staffing_statuses[row.pk]
        if row.project_room_id in self.project_names:
            result["project_name"] = self.project_names[row.project_room_id]
        if available(self.policy, row):
            result.setdefault("actions", []).append("operating_day")
        return result

    def create(self, context, data):
        link = room_link(context, data["project_room_id"])
        check_target(context, self.resource_code, link.project.department_id, data)
        starts, ends = instant(data["planned_start_at"]), instant(data["planned_end_at"])
        business_date = day(data["business_date"])
        validate_new_shift_period(link, business_date, starts, ends)
        participants = planned_people(context, link, starts, ends, data)
        return create_shift(
            project_room_id=link.pk, shift_key=request_key(self.request, self.resource_code),
            shift_code=data["shift_code"], business_date=business_date,
            planned_start_at=starts, planned_end_at=ends,
            participants=participants, actor_id=context.current_user().pk,
        )


def room_readings():
    return MetricCapture.objects.select_related("project").filter(
        scope_code=MetricCapture.Scope.ROOM_DAY, reading_kind_code=MetricCapture.ReadingKind.SNAPSHOT,
    )


class Readings(BusinessIdentityMixin, PMList):
    resource_code = "pm.reading"
    writable_fields = READING_WRITE
    required_fields = ("project_room_id", "business_date", "captured_at")
    read_fields = {key: key for key in (*READING_FIELDS, "revision_no")}

    def queryset(self):
        return annotated(room_readings(), "reading")

    def create(self, context, data):
        room = room_link(context, data["project_room_id"])
        check_target(context, self.resource_code, room.project.department_id, data)
        if not any(data.get(key) is not None for key in READING_MONEY):
            raise ValidationError("请至少填写一项经营读数。")
        return record_metric_capture(
            project_id=room.project_id, project_room_id=room.pk, business_date=day(data["business_date"]),
            scope_code=MetricCapture.Scope.ROOM_DAY, reading_kind_code=MetricCapture.ReadingKind.SNAPSHOT,
            captured_at=instant(data["captured_at"]), source_system_code="MBOSS_WORKBENCH",
            source_record_key=request_key(self.request, self.resource_code), source_version_key="1",
            actor_id=context.current_user().pk, **{key: data.get(key) for key in READING_MONEY},
        )

class ConfirmReading(ResourceAPIView):
    resource_code = "pm.reading"
    action_map = {"post": "confirm"}

    def post(self, request, pk):
        validate_query(request)
        if request.data != {}:
            raise ValidationError("读数确认不能同时改写字段。")
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(request.user)
            row = related(context, self.resource_code, room_readings(), pk=pk)
            context.require_object(self.resource_code, "confirm", row)
            record = confirm_metric_capture(row.pk, actor_id=context.current_user().pk)
            record_change(actor=context.current_user(), resource=f"{self.resource_code}.action.confirm",
                          action="policy.write", target=record)
        return Response(status=204)


class MonthlyMetrics(PMList):
    resource_code = "pm.month_metric"
    action_map = {"get": "view"}
    pagination_class = MetricPagination
    read_fields = {**{key: key for key in METRIC_FIELDS}, "project_name": "project_version.project_name_snapshot",
                   "department_name": "project_version.department_name_snapshot"}

    def queryset(self):
        rows = _latest_confirmed(MonthlyMetric, ("project_id", "period_month")).select_related("project_version")
        # 明细入口共用原查询，只在列表请求中采用筛选和排序。
        if hasattr(self, "permitted_filters"):
            return filter_metrics(rows, self.request.query_params, self.permitted_filters)
        return rows

    @projected_list
    def get(self, request):
        self.permitted_filters = metric_filters(self.policy)
        if "period_month" in request.query_params and "period_month" in self.permitted_filters:
            self.ordering = ("period_month", "pk")
        response = super().get(request)
        response.data["filter_fields"] = self.permitted_filters
        scoped = self.policy.scope(self.resource_code, "view").filter(self.queryset())
        response.data["filter_totals"] = filtered_metric_totals(scoped, self.policy) if response.data["count"] else {}
        # 小计只采用本页已投影的明文。有脱敏、缺数或待复核的行时不返回可反推金额的小计。
        amounts = [item.get("total_gmv") for item in response.data["results"]]
        if amounts and all(value is not None and value != "***" for value in amounts):
            response.data["gmv_page_total"] = money.fmt(money.sum_money(amounts), 6)
        return response

    def prepare_page(self, rows):
        stale = stale_rollup_session_ids(rows)
        for row in rows:
            row.requires_source_review = bool(row.no_live_invalidated_at or row.live_fact_invalidated_at or stale.get(row.pk))
            if row.requires_source_review:
                # 发布失效的直播汇总时保留独立确认的 GSV，依赖实播的数据等待重算。
                row.total_gmv = row.total_ad_spend = row.live_duration_seconds = None
            # 列表和详情共用本页准备逻辑。不能用推算率和一项明文金额还原被隐藏的另一项。
            fields = self.policy.read_fields(self.resource_code, "view", row)
            row.implied_refund_rate = None
            if all(fields[key] == GrantField.ReadState.PLAIN for key in ("total_gmv", "final_gsv")):
                row.implied_refund_rate = monthly_refund_rate(row.total_gmv, row.final_gsv, row.gsv_confirmation_note)


class MonthResults(BusinessIdentityMixin, PMList):
    resource_code = "pm.month_result"
    action_map = {"get": "view"}
    read_fields = {**{key:key for key in RESULT_FIELDS}, **RESULT_HISTORY}

    def queryset(self):
        return _latest_confirmed(MonthResult, ("project_id", "period_month")).select_related("project_version")

    def prepare_page(self, rows):
        reviews = month_result_source_reviews([row.pk for row in rows])
        for row in rows:
            review = month_result_review_payload(row, reviews.get(row.pk, []))
            row.requires_source_review = review["requires_source_review"]
            for key in review["source_review_fields"]:
                setattr(row, key, None)


urlpatterns = [
    path("", include("apps.pm.today_api")),
    path("", include("apps.pm.profit_ranking")),
    path("", include("apps.pm.board_progress_api")),
    path("projects/<int:pk>/role-month-basis/",RoleBasis.as_view()),
    path("", include("apps.pm.project_team_api")),
    path("", include("apps.pm.project_health_api")),
    path("", include("apps.pm.exception_api")),
    path("", include("apps.pm.project_sales_api")),
    path("", include("apps.pm.project_penalty_api")),
    path("", include("apps.pm.brand_statement_api")),
    path("", include("apps.pm.department_transfer_api")),
    path("", include("apps.pm.budget_api")),
    path("", include("apps.pm.schedule_release_api")),
    path("", include("apps.pm.project_management_api")),
    path("", include("apps.pm.live_workbench")),
    path("self-gsv/", include("apps.pm.self_gsv_api")),
    path("", include("apps.pm.funnel_api")),
    path("", include("apps.pm.host_report_api")),
    path("", include("apps.pm.external_rank_api")),
    path("", include("apps.pm.revenue_board_api")),
    path("", include("apps.pm.client_delivery_api")),
    path("", include("apps.pm.shift_operating_api")),
    path("", include("apps.pm.violation_api")),
    path("clients/", Clients.as_view()), path("rooms/", Rooms.as_view()), path("projects/", Projects.as_view()),
    path("project-rooms/", ProjectRooms.as_view()), path("members/", Members.as_view()), path("shifts/", Shifts.as_view()),
    path("shifts/host-options/", ShiftHostOptions.as_view()),
    path("shifts/", include("apps.pm.week_schedule_api")),
    path("shifts/bind-member/", ShiftMemberBinding.as_view()),
    path("shifts/<int:pk>/staffing-review/", ShiftStaffingReview.as_view()),
    path("shifts/<int:pk>/repeat/", ShiftRepeat.as_view()),
    path("shifts/project-options/", ShiftProjectOptions.as_view()),
    path("shifts/projects/<int:project_id>/room-options/", ShiftRoomOptions.as_view()),
    path("readings/", Readings.as_view()), path("readings/<int:pk>/confirm/", ConfirmReading.as_view()),
    path("monthly-metrics/", MonthlyMetrics.as_view()), path("month-results/", MonthResults.as_view()),
]

urlpatterns += command_routes((("clients", Clients), ("rooms", Rooms), ("projects", Projects),
                               ("project-rooms", ProjectRooms), ("members", Members), ("shifts", Shifts),
                               ("readings", Readings), ("monthly-metrics", MonthlyMetrics), ("month-results", MonthResults)))

urlpatterns += labor_urls

urlpatterns += close_urls
urlpatterns += month_workspace_urls
