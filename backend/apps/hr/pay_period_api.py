"""工资试算及奖扣登记共用的计薪月份任职选择。"""
from apps.infra.api.pagination import report_snapshot, validate_query
from apps.rbac.api.base import ResourceAPIView
from .attendance_api import AttendancePagination, query_month
from .payroll_workspace import selected_department
from .services.payroll_processing import payroll_assignments


class PayPeriodAssignments(ResourceAPIView):
    """按业务动作的必填字段求可办理部门，先限制范围再计算分页总数。"""
    action_map = {"get": "create"}
    required_fields = ()

    @report_snapshot()
    def get(self, request):
        validate_query(request, AttendancePagination.allowed_query_params)
        month = query_month(request.query_params.get("period_month"))
        self.policy.require_query_fields("hr.employee", "view", ("hired_on", "left_on", "effective_on"))
        departments = self.policy.departments_with_access(self.resource_code, "create", writable_fields=self.required_fields)
        candidates = self.policy.scope("hr.employee", "view").filter(payroll_assignments(month)).filter(
            department_id__in=departments).order_by("pk")
        if "workspace_department" in request.query_params:
            self.policy.require_query_fields("hr.employee", "view", ("department_id",))
            candidates = candidates.filter(department_id=selected_department(self.policy, request.query_params["workspace_department"]))
        pagination = AttendancePagination()
        page = pagination.paginate_queryset(candidates, request)
        response = pagination.get_paginated_response([self.policy.project("hr.employee", "view", row, {
            "id": row.pk, "full_name": row.employment.employee.full_name, "employee_no": row.employment.employee_no,
            "effective_on": row.valid_from, "position_name": row.position_name}) for row in page])
        response["Cache-Control"] = "private, no-store"
        return response
