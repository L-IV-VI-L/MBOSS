"""工资奖扣登记、原单确认和供工资试算选用的明细。"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.urls import path

from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, check_target, positive_id, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from .attendance_api import AttendancePagination, query_month
from .models import RecordStatus
from .services import wage_entries as service
from .services.payroll import confirm_payroll_adjustment, payroll_adjustment_amount
from .services.payroll_processing import whole_month
from .services.payroll_versions import effective_payroll_records
from .wage_entry_declaration import COMMANDS, CREATE, RESOURCE


def projected(policy, row):
    # 单据列表和试算候选共用字段投影，脱敏与隐藏金额不会触发解密。
    values = {"id": row.pk, "period_month": row.period_month, "employee_name": row.employment.employee.full_name,
              "entry_kind": row.adjustment_category_code, "entry_amount": True, "source_record_key": row.source_record_key,
              "reason": row.reason, "status_code": row.status_code, "confirmed_at": row.confirmed_at,
              "revision_no": row.revision_no, "supersedes_id": row.supersedes_id}
    return policy.project(RESOURCE, "view", row, values, plain_loaders={"entry_amount": payroll_adjustment_amount})


class WageEntries(BusinessListView):
    resource_code = RESOURCE
    required_fields = writable_fields = CREATE
    pagination_class = AttendancePagination
    ordering = ("-pk",)

    def queryset(self):
        qs = service.rows().annotate(newer=Exists(service.rows().filter(supersedes_id=OuterRef("pk"))),
            frozen=Exists(service.confirmed_gross(OuterRef("employment_id"), OuterRef("period_month"))))
        if "period_month" in self.request.query_params:
            self.policy.require_query_fields(RESOURCE, "view", ("period_month",))
            qs = qs.filter(period_month=query_month(self.request.query_params["period_month"]))
        return qs

    def present(self, row):
        result = projected(self.policy, row)
        eligible = not row.newer and not row.frozen and service.reviewable(self.policy, row) and result.get("status_code") in (
            RecordStatus.DRAFT, RecordStatus.CONFIRMED)
        result.update(command_projection(self.policy, RESOURCE, row, COMMANDS, available=lambda action:
            eligible and (action == "revise" or result["status_code"] == RecordStatus.DRAFT)))
        return result

    def create(self, context, data):
        return service.register(context, positive_id(data["assignment_id"]), whole_month(data["period_month"]), data)


class ConfirmWageEntry(RowCommand):
    resource_code, action, action_map, specs = RESOURCE, "confirm", {"post": "confirm"}, COMMANDS
    lock_row_first = False

    def get_queryset(self):
        return service.rows()

    def apply(self, context, row, data):
        confirm_payroll_adjustment(row.pk, actor_id=context.current_user().pk)


class ReviseWageEntry(ConfirmWageEntry):
    action, action_map = "revise", {"post": "revise"}

    def apply(self, context, row, data):
        service.revise(context, row, data)


class WageAssignments(ResourceAPIView):
    resource_code, action_map = RESOURCE, {"get": "create"}

    def get(self, request):
        validate_query(request, AttendancePagination.allowed_query_params)
        self.policy.require_query_fields("hr.employee", "view", ("hired_on", "left_on", "effective_on"))
        month = query_month(request.query_params.get("period_month"))
        candidates = self.policy.scope("hr.employee", "view").filter(service.assignments(month))
        departments = []
        for dept in candidates.order_by().values_list("department_id", flat=True).distinct():
            try:
                check_target(self.policy, RESOURCE, dept, dict.fromkeys(CREATE))
            except PolicyDenied:
                continue
            departments.append(dept)
        pagination = AttendancePagination()
        page = pagination.paginate_queryset(candidates.filter(department_id__in=departments).order_by("pk"), request)
        return pagination.get_paginated_response([self.policy.project("hr.employee", "view", row, {
            "id": row.pk, "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no,
            "effective_on": row.valid_from, "position_name": row.position_name}) for row in page])


class ChoicePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "assignment_id", "period_month")


class WageChoices(ResourceAPIView):
    resource_code, action_map = RESOURCE, {"get": "view"}

    def get(self, request):
        validate_query(request, ChoicePagination.allowed_query_params)
        month = query_month(request.query_params.get("period_month"))
        raw = request.query_params.get("assignment_id", "")
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
            raise ValidationError("请选择计薪任职。")
        self.policy.require_query_fields("hr.employee", "view", ("hired_on", "left_on", "effective_on"))
        assignment = related(self.policy, "hr.employee", service.assignments(month), pk=positive_id(int(raw)))
        self.policy.require_query_fields(RESOURCE, "view", ("period_month", "status_code", "employee_name"))
        # 只列该任用本月已确认、且未被有效应发采用的原单。已有工资的修订仍可沿用原选择。
        candidates = self.policy.scope(RESOURCE, "view").filter(service.current_confirmed()).filter(
            employment_id=assignment.employment_id, period_month=month
        ).exclude(payroll_lines__payroll_record_id__in=effective_payroll_records("gross")).order_by("pk")
        permitted = [row for row in candidates if service.reviewable(self.policy, row)]
        paginator = ChoicePagination()
        return paginator.get_paginated_response([projected(self.policy, r) for r in paginator.paginate_queryset(permitted, request)])


urlpatterns = [
    path("wage-entries/", WageEntries.as_view()),
    path("wage-entries/assignments/", WageAssignments.as_view()),
    path("wage-entries/choices/", WageChoices.as_view()),
    path("wage-entries/<int:pk>/confirm/", ConfirmWageEntry.as_view()),
    path("wage-entries/<int:pk>/revise/", ReviseWageEntry.as_view()),
]
