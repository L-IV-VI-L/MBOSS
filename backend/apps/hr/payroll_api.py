"""正式工作台查询有效实发版本，按历史计薪归属及独立金额授权读取。"""

from datetime import date
import re

from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination, validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.row_commands import command_projection
from .payroll_models import PayrollAdjustment
from .services.payroll import confirmed_net_amount, payroll_adjustment_amount
from .services.payroll_slip import read_confirmed_payroll_amounts
from .workbench_actions import net_rows
from .workbench_specs import PAYROLL_ACTIONS


class PayrollPagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month")


def read_lines(row):
    """只在工资明细字段获明文权限时解密，逐行保留实际采用的工资、绩效或奖扣来源。"""
    lines = list(row.lines.order_by("line_no"))
    amounts = read_confirmed_payroll_amounts(row, lines)["lines"]
    return [{**item, "wage_standard_id": line.wage_standard_id, "performance_item_id": line.performance_item_id,
             "adjustment_id": line.adjustment_id} for line, item in zip(lines, amounts, strict=True)]


def read_supplements(row):
    """历史工资冻结值独立于其后补差，草稿和确认记录分别显示。"""
    return [{"supplement_month": item.period_month, "source_record_key": item.source_record_key,
             "adjustment_amount": payroll_adjustment_amount(item), "reason": item.reason, "status_code": item.status_code}
            for item in PayrollAdjustment.objects.filter(original_payroll_record=row).order_by("pk")]


def salary_values(row):
    return {"id": row.pk, "period_month": row.batch.period_month, "batch_code": row.batch.batch_code,
            "batch_revision": row.batch.revision_no, "employee_no": row.employee_no_snapshot,
            "employee_name": row.employee_name_snapshot, "department_name": row.department_name_snapshot,
            "currency_code": row.currency_code, "net_amount": "***", "confirmed_at": row.confirmed_at}


class ConfirmedPayroll(ResourceAPIView):
    resource_code = "hr.payroll"
    action_map = {"get": "view"}

    def get(self, request):
        """按任用查询每个批次的有效实发，包括尚有后继草稿的旧版。"""
        # 普通工资在计薪开始日固定归属。独立补差沿用原工资的任职和部门。
        scoped = self.policy.scope(self.resource_code, self.action).filter(net_rows())
        month = request.query_params.get("period_month")
        if month is not None:
            self.policy.require_query_fields(self.resource_code, self.action, ("period_month",))
            if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month):
                raise ValidationError("请选择工资所属月。")
            try:
                selected_month = date.fromisoformat(month + "-01")
            except ValueError as error:
                raise ValidationError("请选择有效的工资所属月。") from error
            scoped = scoped.filter(batch__period_month=selected_month)
        pagination = PayrollPagination()
        page = pagination.paginate_queryset(scoped.order_by("pk"), request)
        results = []
        for row in page:
            # 仅当此记录上金额字段为明文才加载密文并解密。脱敏态使用固定占位，
            # 统一投影负责写成功审计，审计失败中止响应。
            values = self.policy.project(self.resource_code, self.action, row, salary_values(row),
                                         plain_loaders={"net_amount": confirmed_net_amount})
            commands = command_projection(self.policy, self.resource_code, row, PAYROLL_ACTIONS)
            states = self.policy.read_fields(self.resource_code, "view", row)
            if any(states.get(key) == "PLAIN" for key in ("business_period_start", "business_period_end", "batch_kind_code",
                                                          "payroll_lines", "supplements")):
                commands["actions"].insert(0, "detail")
            if commands["actions"]:
                values.update(commands)
            results.append(values)
        response = pagination.get_paginated_response(results)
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
        detail = self.policy.project(self.resource_code, "view", row, values, plain_loaders={"net_amount": confirmed_net_amount})
        # 两组明细分别由独立的敏感字段授权，标记通过投影及审计后才展开该行明细。
        for field, load in (("payroll_lines", read_lines), ("supplements", read_supplements)):
            if detail.get(field) is True:
                detail[field] = load(row)
        return Response(detail)
