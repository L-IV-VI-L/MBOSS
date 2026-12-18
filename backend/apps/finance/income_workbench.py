"""正式财务结算台账。写入及确认在项目归属、动作和字段权限内完成。"""
from apps.rbac.api.business import projected_list
from apps.pm.business_identity import business_context
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef
from django.urls import path
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, with_current_settlement_feedback
from apps.pm.services.metrics import _digest
from apps.pm.services.operations import _required_text
from apps.pm.workbench_params import report_month
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied
from .income_declaration import AMEND_FIELDS, OPTIONAL_SOURCE_FIELDS, SOURCE_FIELDS
from .invoice_source_access import can_start
from .services.invoices import invoice_settlement_sources
from .models import FinancialAction
from .services.income import record_income, void_income
from .services.maintenance import version
from .workbench import _data, _project


class IncomeLedger(ResourceAPIView):
    resource_code = "finance.income"
    action_map = {"get": "view", "post": "create"}
    commands = {"confirm": ((), ()), "revise": (AMEND_FIELDS, OPTIONAL_SOURCE_FIELDS),
                "void_draft": (("correction_reason",), ())}

    def can_review_void(self, row):
        """涉及实际结款或净额的原单也须能明文核对相应金额。"""
        states = self.policy.read_fields(self.resource_code, "view", row)
        amounts = (field for field in OPTIONAL_SOURCE_FIELDS if getattr(row, field) is not None)
        return all(states.get(k) == "PLAIN" for k in (*SOURCE_FIELDS, *amounts, "status_code", "revision_no"))

    @staticmethod
    def can_revise(row):
        """只允许从本工作台撤销的结算草稿续录，其他来源的作废记录仍只供回查。"""
        return row.status_code == "CONFIRMED" or (
            row.status_code == "VOID" and row.source_system_code == "MBOSS_SETTLEMENT")

    def queryset(self):
        return SettlementFeedback.objects.select_related("project").filter(feedback_kind_code="SETTLEMENT")

    def present(self, row, offer_invoice=False):
        values = {key: getattr(row, key) for key in ("id", "project_id", "business_period_month", "settlement_period_month",
                  "recognized_income_amount", "settlement_amount", "net_settlement_amount", "source_reference", "status_code", "revision_no", "supersedes_id", "correction_reason")}
        values.update(settlement_no=row.financial_record_key, settled_at=row.occurred_at)
        data = self.policy.project(self.resource_code, "view", row, values)
        # 月结证据回查直接传入已采用的历史原件，不带列表的版本标记，也不应提供办理动作。
        if hasattr(row, "has_newer") and data.get("status_code") in ("DRAFT", "CONFIRMED", "VOID"):
            draft = row.status_code == "DRAFT" and not row.has_newer
            allowed = {
                "confirm": draft,
                "void_draft": draft and row.source_system_code == "MBOSS_SETTLEMENT" and self.can_review_void(row),
                "revise": not row.has_newer and self.can_revise(row),
            }
            data.update(command_projection(self.policy, self.resource_code, row, self.commands, available=allowed.get))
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
            scope = (row.project.department_id,row.confirmed_department_id)
            if row.pk in invoice_sources and scope not in departments:
                departments[scope] = can_start(self.policy, row)
            results.append(self.present(row, row.pk in invoice_sources and departments[scope]))
        return results

    @projected_list
    @business_context
    def get(self, request, pk=None):
        # 在同一次列表查询中判断版本，避免按每行额外查询；提交时仍在项目锁内复核。
        later = self.queryset().filter(feedback_key=OuterRef("feedback_key"), revision_no__gt=OuterRef("revision_no"))
        rows = self.policy.scope(self.resource_code, "view").filter(self.queryset()).annotate(has_newer=Exists(later))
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
            if action == "void_draft" and not self.can_review_void(row):
                raise PolicyDenied("field")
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
            elif action == "void_draft":
                result = void_income(row, values["correction_reason"], request.user.pk)
            elif action == "revise" and self.can_revise(row):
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
