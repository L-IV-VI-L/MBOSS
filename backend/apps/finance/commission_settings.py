"""财务按项目授权范围核对已确认的利润提成和历次成本归属。"""
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.utils import timezone
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.workbench_params import report_month
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from kit import money
from .models import CommissionCostAssignment
from .services import commission_costs
from .settings_declaration import ACTION, RESOURCE
from .workbench import _data


def ym(day):
    return day.isoformat()[:7] if day else None


def may_edit(policy, item, prior):
    """调月前须能核对原单，版本与并发控制字段均由服务端生成。"""
    fields = policy.read_fields(RESOURCE, "view", item)
    needed = {"amount", "performance_month", "confirmation_month", "cost_month", "project_name", "revision", "state"}
    if any(fields.get(key) != "PLAIN" for key in needed):
        raise PolicyDenied("field")
    policy.require_object(RESOURCE, ACTION, item)
    keys = ("cost_month", "reason") if prior else ("cost_month",)
    policy.require_write_fields(RESOURCE, ACTION, item, keys)


def present(policy, item, *, detail=False):
    prior = CommissionCostAssignment.objects.filter(item_key=item.item_key).order_by("-revision").first()
    states = policy.read_fields(RESOURCE, "view", item)
    values = dict(id=item.pk, project_name=item.member.project.name, employee_name=item.employee.full_name,
        amount=True, performance_month=ym(item.period_month), confirmation_month=ym(timezone.localdate(item.confirmed_at)),
        cost_month=ym(prior.cost_month) if prior else None, revision=prior.revision if prior else 0,
        state="ASSIGNED" if prior and prior.item_id == item.pk else "REVISED" if prior else "PENDING",
        basis_id=item.performance_input.profit_basis_result_id, payment_month=None)
    if states.get("payment_month") == "PLAIN":
        payment = commission_costs.latest_payment(item)
        values["payment_month"] = ym(timezone.localdate(payment.occurred_at)) if payment else None
    output = policy.project(RESOURCE, "view", item, values, plain_loaders={
        "amount": lambda row: money.fmt(get_performance_item_amounts(row).net_amount)})
    # 打开财务原单才读取归属历史。逐字段筛选，付款回执晚到时仍能沿绩效和工资单回查。
    if detail and states.get("history") == "PLAIN":
        history = []
        for original in CommissionCostAssignment.objects.filter(item_key=item.item_key).select_related("payment").order_by("-revision"):
            facts = {"revision": original.revision, "reason": original.reason, "cost_month": ym(original.cost_month),
                "performance_month": ym(original.performance_month), "confirmation_month": ym(original.confirmation_month)}
            if states.get("payment_month") == "PLAIN":
                # 归属原单引用当时已确认的回执。顶部展示当前回执，两者可追溯晚到或更正的发薪记录。
                facts["payment_month"] = ym(timezone.localdate(original.payment.occurred_at)) if original.payment_id else None
            history.append({"id": original.pk, "item_id": original.item_id, "at": timezone.localtime(original.created_at).isoformat(),
                            **{k:v for k,v in facts.items() if states.get(k) == "PLAIN"}})
        output["history"] = history
    try:
        may_edit(policy, item, prior)
        output["can_assign"] = True
    except PolicyDenied:
        output["can_assign"] = False
    return output


class CommissionSettings(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view", "post": ACTION}

    @projected_list
    def get(self, request, pk=None):
        query = self.policy.scope(RESOURCE, "view").filter(commission_costs.candidates()).select_related("employee")
        if pk is not None:
            validate_query(request)
            item = self.policy.scope(RESOURCE, "view").get(query, pk)
            response = Response(present(self.policy, item, detail=True))
        else:
            pager = APIPagination()
            pager.allowed_query_params = (*pager.allowed_query_params, "performance_month", "cost_month", "state")
            validate_query(request, pager.allowed_query_params)
            if "performance_month" in request.query_params:
                self.policy.require_query_fields(RESOURCE, "view", ("performance_month",))
                query = query.filter(period_month=report_month(request, "performance_month"))
            if "cost_month" in request.query_params:
                self.policy.require_query_fields(RESOURCE, "view", ("cost_month",))
                # 只按当前财务原单筛选，同一笔改月后不能继续出现在原月份。
                booked = CommissionCostAssignment.objects.filter(item_key=OuterRef("item_key"),
                    cost_month=report_month(request, "cost_month"), successor__isnull=True)
                query = query.filter(Exists(booked))
            if "state" in request.query_params:
                self.policy.require_query_fields(RESOURCE, "view", ("state",))
                state = request.query_params["state"]
                if state not in ("PENDING", "ASSIGNED"):
                    raise ValidationError("请选择有效的归属状态。")
                assigned = CommissionCostAssignment.objects.filter(item_id=OuterRef("pk"), successor__isnull=True)
                query = query.filter(Exists(assigned) if state == "ASSIGNED" else ~Exists(assigned))
            page = pager.paginate_queryset(query.order_by("-pk"), request)
            response = pager.get_paginated_response([present(self.policy, row) for row in page])
            filters = []
            for key in ("performance_month", "cost_month", "state"):
                try:
                    self.policy.require_query_fields(RESOURCE, "view", (key,))
                    filters.append(key)
                except PolicyDenied:
                    continue
            response.data["filters"] = filters
        response["Cache-Control"] = "private, no-store"
        return response

    def post(self, request, pk):
        validate_query(request)
        data = _data(request, ("cost_month", "revision"), ("reason",))
        month = commission_costs.month_date(data["cost_month"])
        with control_transaction():
            policy = for_user(request.user)
            item = policy.scope(RESOURCE, "view").get(commission_costs.candidates(), pk)
            prior = CommissionCostAssignment.objects.filter(item_key=item.item_key).order_by("-revision").first()
            may_edit(policy, item, prior)
            if "reason" in data:
                policy.require_write_fields(RESOURCE, ACTION, item, ("reason",))
            saved = commission_costs.assign(item, month, data["revision"], data.get("reason", ""), request.user.pk)
            if not prior or saved.pk != prior.pk:
                record_change(actor=request.user, action="policy.write", resource=RESOURCE, target=saved)
        return Response(status=204)
