"""正式工作台查询有效实发版本，按历史计薪归属及独立金额授权读取。"""

from functools import partial

from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.declarations import Ownership
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.policy import PolicyDenied
from .payroll_filters import PAY, PayrollPagination, _month, filter_payroll, query_fields, readable_payroll_jobs
from .roster_filters import readable
from .payroll_models import PayrollAdjustment
from .performance_result_models import PerformanceItem
from .payroll_month_totals import add_month_totals, calendar_totals
from .payroll_wage_source import adopted_wages
from .services.wage_entries import rows as wage_entries
from .services.manual_adjustments import payroll_sources as manual_adjustment_sources
from .wage_entry_declaration import RESOURCE as WAGE_ENTRY
from .services.payroll import confirmed_net_amount, confirmed_payroll_amount, payroll_adjustment_amount
from .services.payroll_slip import gross_composition, read_confirmed_payroll_amounts
from .social_bill_access import payroll_social_bill
from .workbench_actions import net_rows, roster_rows
from .workbench_specs import PAYROLL_ACTIONS


DETAIL_AMOUNTS = ("gross_amount", "personal_social_amount", "tax_amount")


def read_lines(row, lines):
    """只在工资明细字段获明文权限时解密，逐行保留实际采用的工资、绩效或奖扣来源。"""
    amounts = read_confirmed_payroll_amounts(row, lines)["lines"]
    return [{**item, "wage_standard_id": line.wage_standard_id, "performance_item_id": line.performance_item_id,
             "adjustment_id": line.adjustment_id} for line, item in zip(lines, amounts, strict=True)]


def add_commission_sources(policy, lines):
    """在工资明细按项目、绑定及字段权限回查被采用的自定义方案版本。"""
    by_id = {line["performance_item_id"]: line for line in lines if line["performance_item_id"]}
    if not by_id:
        return
    from .custom_commission_api import readable_rule_projects
    try:
        projects = readable_rule_projects(policy)
        scope = policy.scope("hr.project_plan", "view")
    except PolicyDenied:
        return
    # 从工资行指向的原绩效回查，保证跨项目或规则换版后仍展示当时采用的方案。
    from .models import MemberPlan
    items = PerformanceItem.objects.filter(
        pk__in=by_id, member_plan__in=scope.filter(MemberPlan.objects.all()),
        performance_input__commission_share__run__project__in=projects,
    ).select_related("performance_input__commission_share__run__rule", "member__project",
                     "member_plan__project", "member_plan__project_room__project")
    for item in items:
        try:
            policy.require_object("pm.member", "view", item.member)
            member_fields = policy.read_fields("pm.member", "view", item.member)
            fields = policy.read_fields("hr.project_plan", "view", item.member_plan)
        except PolicyDenied:
            continue
        if member_fields.get("employee_id") != "PLAIN":
            continue
        line = by_id[item.pk]
        if fields.get("project_id") == "PLAIN":
            line["commission_project"] = item.member.project.name
        if fields.get("role_code") == member_fields.get("role_code") == "PLAIN":
            line["role_code"] = item.member_plan.role_code
        if fields.get("plan_name") == "PLAIN":
            line["commission_rule"] = item.performance_input.commission_share.run.rule.name
        if fields.get("plan_version_id") == "PLAIN":
            line["plan_version_id"] = item.plan_version_id


def add_wage_entry_sources(policy, lines):
    """工资包含正式手工奖扣时，按原单的字段权限回读行号和依据。"""
    ids = [line["adjustment_id"] for line in lines if line["adjustment_id"]]
    if not ids:
        return
    try:
        scoped = policy.scope(WAGE_ENTRY, "view")
    except PolicyDenied:
        return
    sources = {row.pk: policy.project(WAGE_ENTRY, "view", row, {"source_record_key": row.source_record_key,
               "reason": row.reason}) for row in scoped.filter(wage_entries()).filter(pk__in=ids)}
    for line in lines:
        item = sources.get(line["adjustment_id"], {})
        if "source_record_key" in item:
            line["wage_entry_reference"] = item["source_record_key"]
        if "reason" in item:
            line["wage_entry_reason"] = item["reason"]


def read_supplements(row):
    """历史工资冻结值独立于其后补差，草稿和确认记录分别显示。"""
    return [{"supplement_month": item.period_month, "source_record_key": item.source_record_key,
             "adjustment_amount": payroll_adjustment_amount(item), "reason": item.reason, "status_code": item.status_code}
            for item in PayrollAdjustment.objects.filter(original_payroll_record=row).order_by("pk")]


def salary_values(row):
    return {"id": row.pk, "period_month": row.batch.period_month, "batch_code": row.batch.batch_code,
            "batch_revision": row.batch.revision_no, "employee_no": row.employee_no_snapshot,
            "employee_name": row.employee_name_snapshot, "department_name": row.department_name_snapshot,
            "currency_code": row.currency_code, "gross_amount": "***", "net_amount": "***", "confirmed_at": row.confirmed_at}


def can_read_calendar(states):
    """进入个人月查询须能识别工资单所属人、月份，并获准读取至少一项金额。"""
    return (states.get("employee_no") == states.get("period_month") == "PLAIN"
            and any(states.get(field) == "PLAIN" for field in ("gross_amount", "net_amount")))


class ConfirmedPayroll(ResourceAPIView):
    resource_code = "hr.payroll"
    action_map = {"get": "view"}

    def get(self, request):
        """按任用查询每个批次的有效实发，包括尚有后继草稿的旧版。"""
        # 普通工资在计薪开始日固定归属。独立补差沿用原工资的任职和部门。
        scoped = self.policy.scope(self.resource_code, self.action).filter(net_rows())
        validate_query(request, PayrollPagination.allowed_query_params)
        fields = query_fields(self.policy)
        filtered = filter_payroll(scoped, request.query_params, self.policy, fields)
        pagination = PayrollPagination()
        page = pagination.paginate_queryset(filtered.order_by("pk"), request)
        results = []
        for row in page:
            # 仅当此记录上金额字段为明文才加载密文并解密。脱敏态使用固定占位，
            # 统一投影负责写成功审计，审计失败中止响应。
            values = self.policy.project(self.resource_code, self.action, row, salary_values(row),
                                         plain_loaders={"gross_amount": partial(confirmed_payroll_amount, field="gross_amount"),
                                                        "net_amount": confirmed_net_amount})
            commands = command_projection(self.policy, self.resource_code, row, PAYROLL_ACTIONS)
            states = self.policy.read_fields(self.resource_code, "view", row)
            calendar = {"employee_no", "period_month"} <= fields and can_read_calendar(states)
            if calendar or any(states.get(key) == "PLAIN" for key in ("business_period_start", "business_period_end", "batch_kind_code",
                                                          "payroll_lines", "supplements", *DETAIL_AMOUNTS)):
                commands["actions"].insert(0, "detail")
            if commands["actions"]:
                values.update(commands)
            results.append(values)
        if "project_id" in request.query_params:
            add_month_totals(self.policy, readable_payroll_jobs(scoped, self.policy), page, results)
        response = pagination.get_paginated_response(results)
        response.data["filter_fields"] = sorted(fields)
        response.data["capabilities"] = {"can_create": False, "create_fields": []}
        return response


class PayrollDetail(ResourceAPIView):
    resource_code = "hr.payroll"
    action_map = {"get": "view"}

    def get(self, request, pk):
        validate_query(request)
        row = self.policy.scope(self.resource_code, "view").get(net_rows(), pk)
        values = {**salary_values(row), "business_period_start": row.batch.business_period_start,
                  "business_period_end": row.batch.business_period_end, "batch_kind_code": row.batch.batch_kind_code,
                  "payroll_lines": True, "supplements": True}
        values.update(dict.fromkeys(DETAIL_AMOUNTS, "***"))
        # 各金额独立投影和审计，隐藏或脱敏字段不会触发对应的解密器。
        loaders = {key: partial(confirmed_payroll_amount, field=key) for key in DETAIL_AMOUNTS}
        detail = self.policy.project(self.resource_code, "view", row, values,
                                     plain_loaders={"net_amount": confirmed_net_amount, **loaders})
        # 两组明细分别由独立的敏感字段授权，标记通过投影及审计后才展开该行明细。
        states = self.policy.read_fields(self.resource_code, "view", row)
        if can_read_calendar(states) and readable(self.policy, PAY, "employee_no", "period_month"):
            detail["income_calendar"] = {"period_month": row.batch.period_month.isoformat()[:7]}
        if detail.get("payroll_lines") is True:
            lines = list(row.lines.order_by("line_no"))
            detail["payroll_lines"] = read_lines(row, lines)
            add_wage_entry_sources(self.policy, detail["payroll_lines"])
            add_commission_sources(self.policy, detail["payroll_lines"])
            if states.get("period_month") == "PLAIN":
                adjustments = manual_adjustment_sources(self.policy, row, lines)
                if adjustments:
                    detail["adopted_performance_adjustments"] = adjustments
            # 汇总可反推出本笔应发，因此要求明细和应发均获当前行明文授权。
            if states.get("gross_amount") == "PLAIN":
                detail["gross_composition"] = gross_composition(detail["payroll_lines"])
            if all(states.get(key) == "PLAIN" for key in ("employee_no", "period_month")):
                wages = adopted_wages(self.policy, row, lines)
                if wages:
                    detail["adopted_wages"] = wages
        if detail.get("supplements") is True:
            detail["supplements"] = read_supplements(row)
        # 工资仅授予脱敏金额时，不能由账单的个人月合计间接反推实扣。
        if all(states.get(key) == "PLAIN" for key in ("employee_no", "period_month", "personal_social_amount")):
            bill = payroll_social_bill(self.policy, row)
            if bill is not None:
                detail["adopted_social_bill"] = bill
        return Response(detail, headers={"Cache-Control": "private, no-store"})


class CalendarPagination(PayrollPagination):
    allowed_query_params = ("period_month", "page", "page_size")


def employee_month_income(policy, request, employee_id, month):
    """同人可能多次入职，各笔工资始终按自身计薪部门、本人绑定及字段权限读取。"""
    rows = policy.scope(PAY, "view").filter(net_rows().select_related("employee")).filter(
        employee_id=employee_id, batch__period_month=month)
    pagination = CalendarPagination()
    page = pagination.paginate_queryset(rows.order_by("pk"), request)
    loaders = {"gross_amount": partial(confirmed_payroll_amount, field="gross_amount"), "net_amount": confirmed_net_amount}
    results = []
    for row in page:
        values = salary_values(row)
        # 本页只展示工资来源与金额。按各笔独立投影、解密及审计。
        results.append(policy.project(PAY, "view", row, {
            key: values[key] for key in ("id", "employee_no", "batch_code", "currency_code", "gross_amount", "net_amount")
        }, plain_loaders=loaders))
    response = pagination.get_paginated_response(results)
    response.data["totals"] = calendar_totals(policy, rows, page, results)
    response.data["period_month"] = month.isoformat()[:7]
    response["Cache-Control"] = "private, no-store"
    return response


def can_read_roster_income(policy, assignment):
    if policy.read_fields("hr.employee", "view", assignment).get("employee_id") != "PLAIN":
        return False
    if not readable(policy, PAY, "employee_no", "period_month"):
        return False
    # 当前任职可读工资时即可查空月。旧部门的历史工资仍须以真实的已确认原单为依据。
    target = Ownership(department_id=assignment.department_id, owner_user_id=assignment.employment.employee.account_id)
    try:
        if can_read_calendar(policy.read_fields(PAY, "view", target)):
            return True
    except PolicyDenied:
        pass
    history = policy.scope(PAY, "view").filter(net_rows()).filter(employee_id=assignment.employment.employee_id)
    gross = policy.departments_with_access(PAY, "view", plain_fields=("gross_amount",))
    net = policy.departments_with_access(PAY, "view", plain_fields=("net_amount",))
    return history.filter(Q(department_id__in=gross) | Q(department_id__in=net)).exists()


class RosterIncomeCalendar(ResourceAPIView):
    """从获准查看的任职解析员工，不接受客户端指定员工或工资归属。"""
    resource_code = "hr.employee"
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, CalendarPagination.allowed_query_params)
        assignment = related(self.policy, self.resource_code,
                             roster_rows("current") | roster_rows("left") | roster_rows("pending"), pk=pk)
        if not can_read_roster_income(self.policy, assignment):
            raise PolicyDenied("field")
        value = request.query_params.get("period_month", timezone.localdate().strftime("%Y-%m"))
        return employee_month_income(self.policy, request, assignment.employment.employee_id, _month(value))


class PayrollIncomeCalendar(ResourceAPIView):
    """从获准查看的工资单解析稳定员工身份，按指定月份复核当时归属和金额权限。"""
    resource_code = PAY
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, CalendarPagination.allowed_query_params)
        self.policy.require_query_fields(PAY, "view", ("employee_no", "period_month"))
        scoped = self.policy.scope(PAY, "view")
        payrolls = net_rows().select_related("employee")
        origin = scoped.get(payrolls, pk)
        if not can_read_calendar(self.policy.read_fields(PAY, "view", origin)):
            raise PolicyDenied("field")
        month = _month(request.query_params["period_month"]) if "period_month" in request.query_params else origin.batch.period_month
        return employee_month_income(self.policy, request, origin.employee_id, month)
