"""月度出勤登记、确认和更正。按出勤版本冻结的部门执行记录和字段授权。"""
import re
from calendar import monthrange

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Prefetch, Q
from django.urls import path

from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.business import BusinessListView, check_target, positive_id, projected_list, related
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from apps.rbac.services.declarations import Ownership
from .attendance_declaration import COMMANDS, CREATE, REQUIRED, RESOURCE
from .attendance_file_api import AttendanceFilePreview, can_preview_attendance_file
from .attendance_models import AttendanceEvidence, AttendanceMonth
from .feishu_attendance_api import FeishuAttendance, FeishuEvidence, readable as readable_feishu
from .services.feishu_attendance import SYSTEM as FEISHU_SOURCE
from .models import Assignment, RecordStatus
from .roster_filters import readable
from .payroll_workspace import filter_context, selected_department
from .services.attendance import confirm_attendance_month
from .services.attendance_ownership import covered_department, month_department
from .services.attendance_workbench import enrolled_in_month, record_workbench_attendance
from .services.payroll_processing import whole_month


def rows():
    return AttendanceMonth.objects.select_related("employee", "employment").annotate(
        newer=Exists(AttendanceMonth.objects.filter(supersedes_id=OuterRef("pk"))),
        has_feishu=Exists(AttendanceEvidence.objects.filter(attendance_month_id=OuterRef("pk"),source_system_code=FEISHU_SOURCE)))


def reviewable(context, row):
    """确认本月计薪总数前，经办人须能读当时的单位、总数及依据。"""
    fields = context.read_fields(RESOURCE, "view", row)
    return all(fields[key] == "PLAIN" for key in ("period_month", "unit_code", "required_units",
                                                   "credited_units", "source_reference", "status_code"))


class AttendancePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month", "workspace_department")


# 候选任职接口仍只接受月份。待补条件涉及的每个字段均须在出勤查询范围明文可见。
LIST_FILTERS = {
    "period_month": ("period_month",),
    "employee_name": ("employee_name",),
    "employee_no": ("employee_no",),
    "work_state": ("employee_no", "credited_units", "status_code", "supersedes_id"),
}


class AttendanceListPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, *LIST_FILTERS, "workspace_department")


def query_month(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", value):
        raise ValidationError("请选择有效月份。")
    return whole_month(value + "-01")


class AttendanceAssignments(ResourceAPIView):
    """在已有花名册授权内选业务月任职。先筛掉无权办理的记录，再分页计算总数。"""
    resource_code = RESOURCE
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        context = self.policy
        validate_query(request, AttendancePagination.allowed_query_params)
        month = query_month(request.query_params.get("period_month"))
        context.require_query_fields(RESOURCE, "view", ("period_month",))
        context.require_query_fields("hr.employee", "view", ("hired_on", "left_on", "effective_on"))
        last = month.replace(day=monthrange(month.year, month.month)[1])
        history = Assignment.objects.filter(status_code=RecordStatus.CONFIRMED, valid_from__lte=last).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=month)).order_by("valid_from")
        candidates = context.scope("hr.employee", "view").filter(history).filter(
            employment__status_code=RecordStatus.CONFIRMED, employment__hired_on__lte=last
        ).filter(Q(employment__left_on__isnull=True) | Q(employment__left_on__gte=month)).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=F("employment__hired_on"))
        ).filter(Q(employment__left_on__isnull=True) | Q(valid_from__lte=F("employment__left_on")))
        candidates = candidates.select_related("employment").prefetch_related(Prefetch(
            "employment__assignments", queryset=history.only("employment_id", "valid_from", "valid_to", "department_id"),
            to_attr="month_spans"))
        selected = None
        if "workspace_department" in request.query_params:
            context.require_query_fields("hr.employee", "view", ("department_id",))
            selected = selected_department(context, request.query_params["workspace_department"])
            candidates = candidates.filter(department_id=selected)
        ids, allowed = [], {}
        for assignment in candidates.order_by("pk").iterator(chunk_size=200):
            spans = ((span.valid_from, span.valid_to, span.department_id) for span in assignment.employment.month_spans)
            dept = covered_department(assignment.employment, month, last, spans)
            if selected is not None and dept != selected:
                continue
            if dept not in allowed:
                try:
                    context.require_object(RESOURCE, "view", Ownership(department_id=dept))
                    check_target(context, RESOURCE, dept, dict.fromkeys(AttendanceList.required_fields))
                    allowed[dept] = True
                except PolicyDenied:
                    allowed[dept] = False
            if allowed[dept]:
                ids.append(assignment.pk)
        pagination = AttendancePagination()
        page = pagination.paginate_queryset(ids, request)
        scoped = context.scope("hr.employee", "view").filter(Assignment.objects.select_related("employment__employee"))
        items = [context.project("hr.employee", "view", row, {
            "id": row.pk, "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no,
            "effective_on": row.valid_from, "position_name": row.position_name,
        }) for row in scoped.filter(pk__in=page).order_by("pk")]
        return pagination.get_paginated_response(items)

class AttendanceList(BusinessListView):
    resource_code = RESOURCE
    writable_fields = CREATE
    required_fields = ("assignment_id", "period_month", *REQUIRED)
    pagination_class = AttendanceListPagination

    @projected_list
    def get(self, request):
        response = super().get(request)
        response.data["filter_fields"] = [
            key for key, fields in LIST_FILTERS.items() if readable(self.policy, RESOURCE, *fields)
        ]
        response.data["preview_file"] = can_preview_attendance_file(self.policy)
        if getattr(settings,"MBOSS_FEISHU_SIMULATION",False):
            try:
                self.policy.require_action(RESOURCE,"sync_feishu")
                response.data["sync_feishu"] = True
            except PolicyDenied:
                pass
        response["Cache-Control"] = "private, no-store"
        return response

    def queryset(self):
        records = rows()
        params = self.request.query_params
        for key, fields in LIST_FILTERS.items():
            if key in params:
                self.policy.require_query_fields(RESOURCE, "view", fields)
        if "period_month" in params:
            records = records.filter(period_month=query_month(params["period_month"]))
        for key, lookup in (("employee_name", "employee__full_name__icontains"), ("employee_no", "employment__employee_no")):
            if key in params:
                value = params[key].strip()
                if not value or len(value) > 128:
                    raise ValidationError("姓名或工号须为 1 至 128 个字符。")
                records = records.filter(**{lookup: value})
        if "work_state" in params:
            # 未匹配任用的旧导入不能在此补数；已交后版办理的记录也只留在历史中。
            records = records.filter(employment__isnull=False, newer=False)
            if params["work_state"] == "pending_actual":
                records = records.filter(status_code=RecordStatus.INCOMPLETE, credited_units__isnull=True)
            elif params["work_state"] == "pending_confirmation":
                records = records.filter(status_code=RecordStatus.DRAFT, credited_units__isnull=False)
            else:
                raise ValidationError("请选择有效的出勤办理进度。")
        if "workspace_department" in params:
            records = filter_context(self.policy, RESOURCE, records, {"workspace_department": params["workspace_department"]})
        return records

    def present(self, row):
        fields = ("id", "period_month", "unit_code", "required_units", "credited_units", "rest_units",
                  "source_reference", "revision_no", "supersedes_id", "adjustment_reason", "status_code")
        values = {key: getattr(row, key) for key in fields}
        values.update(employee_name=row.employee.full_name, employee_no=row.employment.employee_no if row.employment else None)
        result = self.policy.project(RESOURCE, "view", row, values)
        if row.has_feishu and readable_feishu(self.policy,row):
            result["has_feishu_evidence"] = True
        ready = reviewable(self.policy, row) and row.employment_id is not None and not row.newer
        result.update(command_projection(self.policy, RESOURCE, row, COMMANDS, available=lambda action:
            ready and (row.status_code == RecordStatus.DRAFT if action == "confirm" else row.status_code != RecordStatus.VOID)))
        return result

    def create(self, context, data):
        month = whole_month(data["period_month"])
        assignment = related(context, "hr.employee", Assignment.objects.select_related("employment").filter(
            status_code=RecordStatus.CONFIRMED), pk=positive_id(data["assignment_id"]))
        enrolled_in_month(assignment, month)
        check_target(context, RESOURCE, month_department(Assignment, assignment.employment, month), data)
        result = record_workbench_attendance(assignment.employment, month, data, context.current_user().pk)
        # 员工锁内算出的归属也必须与创建权限一致，包括同时调岗的情形。
        check_target(context, RESOURCE, result.department_id, data)
        return result


class AttendanceCommand(RowCommand):
    resource_code = RESOURCE
    specs = COMMANDS
    # 出勤服务先锁实播项目、再锁员工，锁内重查版本；不能在这两把锁之前占用出勤行。
    lock_row_first = False

    def get_queryset(self):
        return rows()

    def apply(self, context, row, data):
        if not reviewable(context, row):
            raise PolicyDenied("field")
        if row.employment_id is None or row.status_code == RecordStatus.VOID:
            raise ValidationError("请先核对该版本的任用和状态。")
        actor_id = context.current_user().pk
        if self.action == "confirm":
            return confirm_attendance_month(row.pk, actor_id=actor_id)
        result = record_workbench_attendance(row.employment, row.period_month, data, actor_id, prior=row)
        # 新版若跨部门，原版的部门授权不足以写新版；失败时事务回滚。
        context.require_object(RESOURCE, "revise", result)
        context.require_write_fields(RESOURCE, "revise", result, data.keys())
        return result


urlpatterns = [path("attendance-months/", AttendanceList.as_view()),
               path("attendance-months/file-preview/", AttendanceFilePreview.as_view()),
               path("attendance-months/assignments/", AttendanceAssignments.as_view()),
               path("attendance-months/feishu/preview/",FeishuAttendance.as_view()),
               path("attendance-months/feishu/apply/",FeishuAttendance.as_view(save_review=True)),
               path("attendance-months/<int:pk>/feishu-evidence/",FeishuEvidence.as_view())]
urlpatterns += [path(f"attendance-months/<int:pk>/{action}/", AttendanceCommand.as_view(action_map={"post": action}))
                for action in COMMANDS]
