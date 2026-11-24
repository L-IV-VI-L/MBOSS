"""正式财务结算台账。写入及确认在项目归属、动作和字段权限内完成。"""
from datetime import date
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, with_current_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied
from .income_declaration import AMEND_FIELDS, OPTIONAL_SOURCE_FIELDS, SOURCE_FIELDS
from .invoice_source_access import can_start
from .services.invoices import invoice_settlement_sources
from .models import FinancialAction
from .services.income import record_income
from .services.maintenance import version
from .workbench import _data, _project


def report_month(request, key="period_month"):
    """读取指定参数中的业务月，未指定时沿用本月。"""
    value = request.query_params.get(key)
    if value is None:
        return timezone.localdate().replace(day=1)
    try:
        month = date.fromisoformat(value + "-01")
        if month.strftime("%Y-%m") != value:
            raise ValueError
        return month
    except (TypeError, ValueError):
        raise ValidationError("月份格式应为年和月。") from None


class IncomeLedger(ResourceAPIView):
    resource_code = "finance.income"
    action_map = {"get": "view", "post": "create"}
    commands = {"confirm": ((), ()), "revise": (AMEND_FIELDS, OPTIONAL_SOURCE_FIELDS)}

    def queryset(self):
        return SettlementFeedback.objects.select_related("project").filter(feedback_kind_code="SETTLEMENT")

    def present(self, row, offer_invoice=False):
        values = {key: getattr(row, key) for key in ("id", "project_id", "business_period_month", "settlement_period_month",
                  "recognized_income_amount", "settlement_amount", "source_reference", "status_code", "revision_no", "supersedes_id", "correction_reason")}
        values.update(settlement_no=row.financial_record_key, settled_at=row.occurred_at)
        data = self.policy.project(self.resource_code, "view", row, values)
        if data.get("status_code") in ("DRAFT", "CONFIRMED"):
            latest = not self.queryset().filter(feedback_key=row.feedback_key, revision_no__gt=row.revision_no).exists()
            data.update(command_projection(self.policy, self.resource_code, row, self.commands, available=lambda cmd:
                        latest and ((cmd == "confirm" and row.status_code == "DRAFT") or
                                    (cmd == "revise" and row.status_code == "CONFIRMED"))))
            data["action_version"] = version(row)
        if offer_invoice:
            data.setdefault("actions", []).append("start_invoice")
        return data

    def for_display(self, rows):
        """整页一次核对结算候选有效性，允许启动开票的动作另按项目部门校验。"""
        candidates = invoice_settlement_sources(self.queryset().filter(pk__in=[row.pk for row in rows]))
        invoice_sources = set(candidates.values_list("pk", flat=True))
        departments = {}
        results = []
        for row in rows:
            department_id = row.project.department_id
            if row.pk in invoice_sources and department_id not in departments:
                departments[department_id] = can_start(self.policy, row)
            results.append(self.present(row, row.pk in invoice_sources and departments[department_id]))
        return results

    def get(self, request, pk=None):
        rows = self.policy.scope(self.resource_code, "view").filter(self.queryset())
        if pk is not None:
            validate_query(request)
            row = rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            return Response(self.for_display([row])[0])
        if "period_month" in request.query_params:
            # 按已授权的业务月过滤，避免通过选择月份探测隐藏字段。
            month = report_month(request)
            self.policy.require_query_fields(self.resource_code, "view", ("business_period_month",))
            rows = rows.filter(business_period_month=month)
        if "current" in request.query_params:
            if request.query_params["current"] != "1":
                raise ValidationError("结算选项参数无效。")
            self.policy.require_query_fields(self.resource_code, "view", ("status_code", "settlement_no"))
            rows = with_current_settlement_feedback(rows)
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "period_month", "current")
        page = pager.paginate_queryset(rows.order_by("-pk"), request)
        result = pager.get_paginated_response(self.for_display(page))
        result.data["capabilities"] = self.policy.create_capabilities(self.resource_code, (*SOURCE_FIELDS, *OPTIONAL_SOURCE_FIELDS))
        return result

    def post(self, request):
        validate_query(request)
        values = _data(request, (*SOURCE_FIELDS, "request_key"), OPTIONAL_SOURCE_FIELDS)
        key = _required_text(values.pop("request_key"), "request_key", 64)
        with control_transaction():
            project = related(self.policy, "pm.project", Project.objects.all(), pk=positive_id(values["project_id"]))
            check_target(self.policy, self.resource_code, project.department_id, values)
            signature = _digest([self.resource_code, "create", request.user.pk, values])
            recorded = FinancialAction.objects.filter(request_key=key).first()
            if recorded:
                if recorded.fingerprint != signature:
                    raise ValidationError("请求标识与原结算内容不符。")
                return Response(status=204)
            row = record_income(project.pk, values["settlement_no"], values, actor_id=request.user.pk)
            FinancialAction.objects.create(resource=self.resource_code, object_id=row.pk, action="create", request_key=key,
                fingerprint=signature, from_state="", to_state=row.status_code, created_by=request.user, updated_by=request.user)
            record_change(actor=request.user, action="policy.write", resource=self.resource_code + ".action.create", target=row)
        return Response(status=204)


class IncomeCommand(IncomeLedger):
    """行操作与版本重送均重新检查当前账号的权限。"""
    def post(self, request, pk):
        validate_query(request)
        action = self.action
        required, optional = self.commands[action]
        values = _data(request, (*required, "action_version", "request_key"), optional)
        key = _required_text(values.pop("request_key"), "request_key", 64)
        expected = values.pop("action_version")
        with control_transaction():
            ref = self.policy.scope(self.resource_code, "view").get(self.queryset(), pk)
            _project(ref.project_id)
            row = self.policy.scope(self.resource_code, action).get(self.queryset().select_for_update(), pk)
            if self.policy.read_fields(self.resource_code, "view", row)["status_code"] != "PLAIN":
                raise PolicyDenied()
            if values:
                self.policy.require_write_fields(self.resource_code, action, row, values.keys())
            signature = _digest([self.resource_code, action, pk, request.user.pk, expected, values])
            previous = FinancialAction.objects.filter(request_key=key).first()
            if previous:
                if previous.fingerprint != signature:
                    raise ValidationError("请求标识与原办理内容不符。")
                return Response(status=204)
            if expected != version(row) or self.queryset().filter(feedback_key=row.feedback_key, revision_no__gt=row.revision_no).exists():
                raise ValidationError("结算版本已变化，请刷新后核对。")
            state = row.status_code
            if action == "confirm" and state == "DRAFT" and row.recognized_income_amount is not None:
                result = confirm_settlement_feedback(row.pk, actor_id=request.user.pk)
            elif action == "revise" and state == "CONFIRMED":
                result = record_income(row.project_id, row.financial_record_key, values, actor_id=request.user.pk, prior=row)
            else:
                raise ValidationError("该结算版本尚不具备本次办理条件。")
            FinancialAction.objects.create(resource=self.resource_code, object_id=pk, action=action, request_key=key,
                fingerprint=signature, from_state=state, to_state=result.status_code, reason=values.get("correction_reason", ""),
                snapshot={"settlement_feedback_id": result.pk}, created_by=request.user, updated_by=request.user)
            record_change(actor=request.user, action="policy.write", resource=self.resource_code + ".action." + action, target=result)
        return Response(status=204)


urlpatterns = [
    path("income/", IncomeLedger.as_view()),
    path("income/<int:pk>/", IncomeLedger.as_view(action_map={"get": "view"})),
    *(path("income/<int:pk>/" + cmd + "/", IncomeCommand.as_view(action_map={"post": cmd})) for cmd in IncomeLedger.commands),
]
