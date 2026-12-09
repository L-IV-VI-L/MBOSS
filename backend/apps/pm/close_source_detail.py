"""月结逐行证据。项目汇总、财务原件、个人分摊明细分别执行对象与字段授权。"""
from decimal import Decimal

from django.urls import path
from kit.money import add
from rest_framework.response import Response
from apps.finance.income_workbench import IncomeLedger
from apps.finance.manual_expenses import ManualExpenses
from apps.finance.services.manual_expenses import rows as manual_expense_rows
from apps.finance.models import ReimbursementPaymentLine
from apps.finance.workbench import Reimbursements
from apps.infra.api.pagination import validate_query
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .labor_api import LaborShares
from .models import ConfirmationStatus, ExpenseInput, MonthResult, MonthResultSource
from .services.allocations import labor_cost_needs_review


RESULT = "pm.month_result"
KIND = MonthResultSource.Kind
LINKS = {"TERMS":"terms_id", "SETTLEMENT":"settlement_feedback_id", "MONTHLY_FINANCE":"monthly_finance_input_id",
         "EXPENSE":"expense_input_id", "SHARED_EXPENSE":"expense_allocation_id"}
COMPONENTS = {"RECOGNIZED_INCOME":"selected_income_amount", "BUSINESS_COST":"business_cost",
              "MANAGEMENT_COST":"management_cost", "SALES_COST":"sales_expense", "LABOR_COST":"labor_cost"}


def evidence_lines(result):
    return result.sources.select_related("settlement_feedback__project","labor_allocation__source__batch",
        "labor_allocation__source__employee_month_cost__employee","labor_allocation__project").order_by("line_no")


def source_target(context, line):
    """从已采用的外键确定来源，用户不能另行指定单号、员工或原件路径。"""
    if line.source_kind_code == KIND.SETTLEMENT:
        view, record, title = IncomeLedger(), line.settlement_feedback, "所用结算收入"
    elif line.source_kind_code == KIND.LABOR:
        view, record, title = LaborShares(), line.labor_allocation, "所用项目人工分摊"
    else:
        return expense_target(context, line.expense_input_id, line.basis_snapshot.get("source_system_code"))
    context.require_object(view.resource_code, "view", record)
    view.policy = context
    return view, record, title


def expense_target(context, expense_id, system):
    if not expense_id:
        return None
    if system == "MBOSS_REIMBURSEMENT":
        payment = ReimbursementPaymentLine.objects.filter(expense_input_id=expense_id,
            approval__resource="finance.reimbursement").values("approval__object_id").first()
        if payment is None:
            return None
        view, title = Reimbursements(), "所用报销原单"
        record = view.queryset().filter(pk=payment["approval__object_id"]).first()
        if record is None:
            return None
    elif system == "FIN_MANUAL_EXPENSE":
        record = manual_expense_rows().filter(project_expense_id=expense_id, confirmed_at__isnull=False).first()
        if record is None:
            return None
        view, title = ManualExpenses(), "所用经营费用原单"
    else:
        return None
    context.require_object(view.resource_code, "view", record)
    view.policy = context
    return view, record, title


def reference(line):
    basis = line.basis_snapshot
    label = basis.get("financial_record_key") or basis.get("source_record_key")
    if label is None:
        return None
    text = f"{label} · {basis.get('source_line_key','')} · v{basis.get('source_version_key','')}"
    if basis.get("payment_reference"):
        text += (f" · 付款 {basis['payment_reference']}（{basis['paid_on']}）"
                 f" · 终审第 {basis['approval_round']} 轮第 {basis['approved_line_no']} 行")
    return text


EXPENSE_LABELS = dict(ExpenseInput.Category.choices)


def expense_category(line):
    """沿用确认时记录的科目；旧月结缺少科目时保留该行金额。"""
    return EXPENSE_LABELS.get(line.basis_snapshot.get("expense_category_code"), "历史未标科目")


def management_summary(lines):
    """每个项目月结版本分别汇总直接费用和当时采用的共享份额。"""
    groups = {}
    for line in lines:
        if line.component_code != MonthResultSource.Component.MANAGEMENT_COST:
            continue
        if line.used_amount is None or line.source_kind_code not in (KIND.EXPENSE, KIND.SHARED_EXPENSE):
            return []
        category = expense_category(line)
        amounts = groups.setdefault(category, {"direct_amount": Decimal("0.00"), "shared_amount": Decimal("0.00")})
        key = "shared_amount" if line.source_kind_code == KIND.SHARED_EXPENSE else "direct_amount"
        amounts[key] = add(amounts[key], line.used_amount)
    return [{"cost_category": category, **{key: format(value,".2f") for key,value in amounts.items()},
             "category_total": format(add(*amounts.values()), ".2f")} for category, amounts in sorted(groups.items())]


def adopted_project_sources(context, result, lines, labor_rows=None):
    states = context.read_fields(RESULT, "view", result)
    rows = []
    for line in lines:
        labor = line.source_kind_code == KIND.LABOR
        identifier = line.labor_allocation.source.batch_id if labor else getattr(line,LINKS[line.source_kind_code])
        label = "人工分摊批次" if labor else line.get_source_kind_code_display()
        values = {"source_summary":f"{label} · {line.get_component_code_display()}", "source_version":identifier,
                  "source_document":reference(line)}
        if line.component_code == MonthResultSource.Component.MANAGEMENT_COST:
            values["source_summary"] += " · " + expense_category(line)
        component = COMPONENTS.get(line.component_code)
        if component == "selected_income_amount" and result.income_basis_code != MonthResult.IncomeBasis.RECOGNIZED:
            component = None
        if component and not labor:
            values[component] = line.used_amount
        data = context.project(RESULT,"view",result,values)
        if component and component in data:
            data["used_amount"] = data.pop(component)
        target = None
        if states["source_document"] == "PLAIN" or (labor and states["labor_cost"] != "HIDDEN"):
            try:
                target = source_target(context,line)
            except PolicyDenied:
                pass
        if target is not None:
            view, record, _ = target
            if states["source_document"] == "PLAIN":
                data["open_source"] = line.pk
            if labor and states["labor_cost"] != "HIDDEN":
                source = context.project(view.resource_code,"view",record,{"allocated_amount":True},
                    plain_loaders={"allocated_amount":lambda r:r.allocated_amount if states["labor_cost"] == "PLAIN" else True})
                if "allocated_amount" in source:
                    project_amount = context.project(RESULT,"view",result,{"labor_cost":source["allocated_amount"]})
                    if "labor_cost" in project_amount:
                        data["used_amount"] = project_amount["labor_cost"]
        if data:
            rows.append(data)
            # 工作台沿用同一次逐字段裁剪，仅在获准查看来源类别时列出本版人工行。
            if labor_rows is not None and labor and states.get("source_summary") == "PLAIN":
                labor_rows.append({key: data[key] for key in ("source_version", "used_amount", "open_source") if key in data})
    return rows


class AdoptedSourceDetail(ResourceAPIView):
    resource_code = RESULT
    action_map = {"get":"view"}

    def get(self, request, pk, source_pk):
        validate_query(request)
        result = related(self.policy,RESULT,MonthResult.objects.filter(status_code=ConfirmationStatus.CONFIRMED),pk=pk)
        if self.policy.read_fields(RESULT,"view",result)["source_document"] != "PLAIN":
            raise PolicyDenied("field")
        line = evidence_lines(result).filter(pk=source_pk).first()
        if line is None:
            raise PolicyDenied()
        target = source_target(self.policy,line)
        if target is None:
            raise PolicyDenied()
        view, record, title = target
        view.request = request
        if isinstance(view,Reimbursements):
            payload = view.detail(record)
        elif isinstance(view,LaborShares):
            # 月结旧版指向其当时采用的行，读取原行不以最新批次替换。
            record.needs_review = type(record).objects.filter(pk=record.pk).filter(labor_cost_needs_review("source__")).exists()
            view.prepare_page([record])
            payload = view.present(record)
        else:
            payload = view.present(record)
        for key in ("actions","action_fields","action_version","revise_bearers"):
            payload.pop(key,None)
        return Response({**payload, "source_title":title, "source_resource":view.resource_code})


urlpatterns = [path("month-results/<int:pk>/sources/<int:source_pk>/",AdoptedSourceDetail.as_view())]
