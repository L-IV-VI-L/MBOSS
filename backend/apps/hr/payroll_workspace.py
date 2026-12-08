"""核薪工作区按原单工资月、历史部门和逐资源授权查询，只返办理数量。"""
from django.db.models import Exists, OuterRef
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.org.models import Department
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .models import Assignment, RecordStatus
from .payroll_filters import _month
from .roster_filters import integer, readable

ATTENDANCE = "hr.attendance_month"
RUN = "hr.payroll_run"
PAY = "hr.payroll"
COST = "hr.employee_cost"


def department_choices(policy):
    """有目录读取权时按目录范围列名；只读任职部门时仅返回该范围已可读的稳定编号。"""
    if readable(policy, "hr.department", "id", "name"):
        return list(policy.scope("hr.department", "view").filter(Department.objects.all())
                    .order_by("name", "pk").values("id", "name"))
    if readable(policy, "hr.employee", "department_id", "employee_id"):
        jobs = policy.scope("hr.employee", "view").filter(Assignment.objects.all())
        return [{"id": pk, "name": None} for pk in jobs.exclude(department_id=None).order_by("department_id")
                .values_list("department_id", flat=True).distinct()]
    return []


def selected_department(policy, value):
    """不可见部门与不存在部门的请求均返回相同拒绝。"""
    dept = integer(value, identifier=True)
    if not any(item["id"] == dept for item in department_choices(policy)):
        raise PolicyDenied()
    return dept


def filter_context(policy, resource, records, params):
    """从核薪页和台账使用同一个部门/月条件。跨部门无唯一归属的原单留在全授权范围。"""
    month_path = "batch__period_month" if resource in (RUN, PAY) else "period_month"
    if "period_month" in params:
        policy.require_query_fields(resource, "view", ("period_month",))
        records = records.filter(**{month_path: _month(params["period_month"])})
    if "workspace_department" not in params:
        return records
    dept = selected_department(policy, params["workspace_department"])
    if resource in (RUN, PAY):
        policy.require_query_fields(resource, "view", ("department_name",))
    else:
        # 出勤和成本台账没有直接公开员工的部门字段。部门关联仅在获准的任职及员工身份内使用。
        policy.require_query_fields("hr.employee", "view", ("employee_id", "department_id"))
        identity = "employee_no" if resource == ATTENDANCE else "employee_name"
        policy.require_query_fields(resource, "view", (identity,))
        jobs = policy.scope("hr.employee", "view").filter(Assignment.objects.filter(
            department_id=dept, employment__employee_id=OuterRef("employee_id")))
        if resource == ATTENDANCE:
            jobs = jobs.filter(employment_id=OuterRef("employment_id"))
        records = records.filter(Exists(jobs))
    return records.filter(department_id=dept)


class PayrollWorkspaceStage(ResourceAPIView):
    """每张卡从自己的查看动作获取范围，汇总时不解密个人金额。"""
    action_map = {"get": "view"}

    def get(self, request):
        # 与台账复用原始版本、有效实发、出勤补正关系及工资批次筛选。
        from .attendance_api import LIST_FILTERS, rows
        from .employee_cost_models import EmployeeMonthCost
        from .processing_api import runs
        from .workbench_actions import net_rows
        validate_query(request, ("period_month", "workspace_department"))
        _month(request.query_params.get("period_month", ""))
        resource = self.resource_code
        with report_snapshot():
            datasets = {ATTENDANCE: rows, RUN: runs, PAY: net_rows, COST: EmployeeMonthCost.objects.all}
            records = self.policy.scope(resource, "view").filter(datasets[resource]())
            records = filter_context(self.policy, resource, records, request.query_params)
            result = {"count": records.count(), "departments": department_choices(self.policy)}
            if resource == ATTENDANCE and readable(self.policy, resource, *LIST_FILTERS["work_state"]):
                result["pending"] = records.filter(newer=False, employment__isnull=False, status_code=RecordStatus.DRAFT,
                                                   credited_units__isnull=False).count()
            if resource == RUN and readable(self.policy, resource, "confirmed_at"):
                result["pending"] = records.filter(confirmed_at__isnull=True).count()
            if resource == COST and readable(self.policy, resource, "status_code"):
                result["pending"] = records.filter(status_code=RecordStatus.DRAFT).count()
        return Response(result, headers={"Cache-Control": "private, no-store"})
