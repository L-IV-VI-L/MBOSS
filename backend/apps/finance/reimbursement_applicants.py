"""正式报销单的人选采用报销日的任职归属。手工填写编号与候选提交共用同一校验。"""
from django.core.exceptions import ValidationError
from django.db.models import F

from apps.rbac.api.business import projected_list
from apps.hr.services.employment import active_assignments_on
from apps.hr.workbench_actions import business_date
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id
from apps.rbac.services.policy import PolicyDenied


class ReimbursementApplicants(ResourceAPIView):
    """仅返回目标部门在业务日可见的员工编号和获准明读的姓名、当次工号。"""
    resource_code = "finance.reimbursement"
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "department_id", "reimbursement_date")
        validate_query(request, pager.allowed_query_params)
        raw_id = request.query_params.get("department_id", "")
        if not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 19:
            raise ValidationError("请选择有效的报销部门。")
        department_id = positive_id(int(raw_id))
        day = business_date(request.query_params.get("reimbursement_date"))
        if not Department.objects.filter(pk=department_id, is_active=True).exists():
            raise PolicyDenied()
        owner = self.policy.require_create(self.resource_code, {"department_id": department_id})
        self.policy.require_write_fields(self.resource_code, "create", owner,
                                        ("applicant_id", "department_id", "reimbursement_date"))
        states = self.policy.read_fields("hr.employee", "view", owner)
        if any(states.get(key) != "PLAIN" for key in ("employee_id", "department_id", "hired_on", "left_on", "effective_on")):
            raise PolicyDenied("field")
        rows = self.policy.scope("hr.employee", "view").filter(active_assignments_on(day)).filter(department_id=department_id)
        columns = {"employee_id": F("employment__employee_id")}
        if states.get("full_name") == "PLAIN":
            columns["full_name"] = F("employment__employee__full_name")
        if states.get("employee_no") == "PLAIN":
            columns["employee_no"] = F("employment__employee_no")
        page = pager.paginate_queryset(rows.values(**columns).distinct().order_by("employee_id"), request)
        response = pager.get_paginated_response(page)
        record_read(actor=request.user, action="create", resource=self.resource_code, target=department_id)
        response["Cache-Control"] = "private, no-store"
        return response
