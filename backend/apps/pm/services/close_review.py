"""项目月结按实际结款月份、项目人工和实际费用月份建立可复验的来源清单。"""
from dataclasses import dataclass
from datetime import datetime, time
from hashlib import sha256
import json
from kit.money import fmt
from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from apps.pm.allocation_models import LaborAllocationBatch, LaborAllocationSource
from apps.pm.models import ExpenseInput, MonthlyFinanceInput, ProjectVersion, SettlementFeedback
from apps.pm.month_result_models import MonthResult
from .allocations import current_project_labor_batches, labor_batch_needs_review
from .count_shares import labor_basis_changed
from apps.pm.models import LiveParticipant
from .live_fact_versions import with_current_live_participants
from .expense_allocation import get_confirmed_project_expense_shares
from .month_results import _latest_confirmed, _month_end, confirm_month_result, record_month_result
from .finance_inputs import operating_settlements
from .business_costs import cost_parts, current_metric


COMPONENTS = {"business_expense_ids":"BUSINESS_COST", "management_expense_ids":"MANAGEMENT_COST",
              "sales_expense_ids":"SALES_COST"}
PAYMENT_COMPONENTS = {"BUSINESS":"BUSINESS_COST", "MANAGEMENT":"MANAGEMENT_COST", "SALES":"SALES_COST"}


def month_versions(month):
    """同一项目取该月结束前最后有效、与该月有交集的项目版本。"""
    start = datetime.combine(month, time.min, tzinfo=timezone.get_default_timezone())
    end = datetime.combine(_month_end(month), time.min, tzinfo=timezone.get_default_timezone())
    eligible = ProjectVersion.timeline.filter(effective_from_at__lt=end).filter(Q(effective_to_at=None) | Q(effective_to_at__gt=start))
    latest = eligible.filter(project_id=OuterRef("project_id")).order_by("-effective_from_at","-revision_no").values("pk")[:1]
    return eligible.filter(pk=Subquery(latest)).select_related("project")


@dataclass
class ExpenseFact:
    row: ExpenseInput
    share_id: int | None
    amount: object
    component: str | None = None
    reference: str = ""


class ClosingSources:
    """清单的版本与源行守恒，确认时再次从同一项目和月份生成。"""
    def __init__(self, version, month):
        self.version, self.month = version, month
        project = version.project_id
        self.income = list(operating_settlements(SettlementFeedback.objects.filter(project_id=project), month).order_by("pk"))
        self.finance = _latest_confirmed(MonthlyFinanceInput, ("project_id","period_month"), project_id=project,
                                         period_month=month).first()
        all_batches = LaborAllocationBatch.objects.filter(period_month=month, status_code="CONFIRMED",
            sources__allocations__project_id=project).exclude(labor_batch_needs_review()).distinct()
        candidates = list(current_project_labor_batches(all_batches, project).order_by("pk"))
        self.labor = [batch.pk for batch in candidates if not labor_basis_changed(batch)]
        self.issues = []
        self.cost_metric = current_metric(project, month) if self.finance and self.finance.expense_rate else None
        if self.finance and self.finance.expense_rate is not None:
            try:
                _, total = cost_parts(self.finance, self.cost_metric)
                if total is None:
                    self.issues.append("主营成本待补基础成本或品牌确认的本月项目 GSV")
            except ValidationError:
                self.issues.append("项目月主营成本超出金额范围或比例无效，请财务核对")
        self.labor_issue = all_batches.count() != len(self.labor)
        if self.labor_issue:
            self.issues.append("人工分摊采用的工资、单位社保、实播或项目范围已变化")
        if not self.income or any(row.settlement_amount is None for row in self.income):
            self.issues.append("缺少本月已确认的最终结款金额")
        if not self.labor:
            self.issues.append("缺少当月已确认的项目人工分摊")
        actual_hosts = with_current_live_participants(LiveParticipant.objects.filter(
            session__project_room__project_id=project, role_code="HOST", left_at__isnull=False,
            session__business_date__gte=month, session__business_date__lt=_month_end(month),
        ))
        allocated_hosts = LaborAllocationSource.objects.filter(batch_id__in=self.labor, allocations__project_id=project)
        if actual_hosts.exclude(employee_id__in=allocated_hosts.values("employee_month_cost__employee_id")).exists():
            self.labor_issue = True
            self.issues.append("本项目已有确认实播的主播尚缺有效人工分摊")
        direct = _latest_confirmed(ExpenseInput, ("expense_key",), project_id=project, period_month=month, assignment_code="DIRECT")
        self.expenses = [ExpenseFact(r,None,r.amount) for r in direct.order_by("pk")]
        shared = get_confirmed_project_expense_shares(project_id=project, period_month=month)
        self.expenses.extend(ExpenseFact(a.expense_input, a.pk, share["amount"]) for a,share in shared.values())
        self.expenses.sort(key=lambda f:f.row.pk)
        self._manual_references()
        self._payment_references()
        manifest = [version.pk, month.isoformat(), [(r.pk,r.revision_no) for r in self.income], self.labor,
                    self.finance.pk if self.finance else None, [(f.row.pk,f.share_id,f.component) for f in self.expenses]]
        from apps.finance.services.commission_costs import postings
        self.commission_ids = list(postings(project, month).values_list("pk", flat=True))
        if self.commission_ids:
            manifest.append({"profit_commissions": self.commission_ids})
        if self.cost_metric:
            manifest.append(self.cost_metric.pk)
        self.digest = sha256(json.dumps(manifest, separators=(",",":")).encode()).hexdigest()
        self.previous = MonthResult.objects.filter(project_id=project,period_month=month).order_by("-revision_no").first()

    def _manual_references(self):
        from apps.finance.models import ManualExpense
        from apps.finance.services.manual_expenses import cost_component
        manual = {f.row.pk:f for f in self.expenses if f.row.source_system_code == "FIN_MANUAL_EXPENSE"}
        for original in ManualExpense.objects.filter(project_expense_id__in=manual, confirmed_at__isnull=False):
            fact = manual[original.project_expense_id]
            fact.component = cost_component(original.expense_subject)
            fact.reference = "已确认的财务经营费用原单"

    def _payment_references(self):
        payment_ids = [f.row.pk for f in self.expenses if f.row.source_system_code == "MBOSS_REIMBURSEMENT"]
        if not payment_ids:
            return
        from apps.finance.models import ReimbursementPaymentLine
        payments = {p.expense_input_id:p for p in ReimbursementPaymentLine.objects.filter(expense_input_id__in=payment_ids)
                    .select_related("approval")}
        for fact in self.expenses:
            if fact.row.source_system_code != "MBOSS_REIMBURSEMENT":
                continue
            payment = payments.get(fact.row.pk)
            if payment is None or payment.paid_on.replace(day=1) != self.month:
                self.issues.append(f"费用 #{fact.row.pk} 未对上付款月份和来源")
                continue
            fact.component = PAYMENT_COMPONENTS.get(payment.category_code)
            fact.reference = f"付款 {payment.payment_reference}（{payment.paid_on}），终审第 {payment.approval.round_no} 轮第 {payment.line_no} 行"
            if fact.component is None:
                self.issues.append(f"费用 #{fact.row.pk} 的一级科目待财务确认月结分类")

    def expense_lines(self, readable):
        """提供同一来源清单的逐行视图，共享费用只取本项目份额。"""
        fields = {value: key for key, value in COMPONENTS.items()}
        rows = []
        for fact in self.expenses:
            row = {"id": fact.row.pk, "document": fact.row.source_record_key, "line": fact.row.source_line_key,
                   "revision": fact.row.revision_no,
                   "category": fact.row.get_expense_category_code_display(),
                   "assignment": "共享分摊" if fact.share_id else "直接项目", "amount": fmt(fact.amount),
                   "payment": fact.reference}
            field = fields.get(fact.component)
            if field and readable.get(field) == "PLAIN":
                row["fixed_field"] = field
            rows.append(row)
        return rows

    def summary(self):
        income = [f"#{r.pk} · 第 {r.revision_no} 版 · {r.financial_record_key} · "
                  f"{fmt(r.settlement_amount) + ' 元' if r.settlement_amount is not None else '金额待核'}" for r in self.income]
        expense = [f"#{f.row.pk} v{f.row.revision_no} {f.row.source_record_key} 行 {f.row.source_line_key} "
                   f"{f.amount} {f.reference}" + (f" 分摊 #{f.share_id}" if f.share_id else "") for f in self.expenses]
        if self.finance:
            def amount(value):
                return fmt(value) + " 元" if value is not None else "未登记"
            expense.append(f"月度财务输入 #{self.finance.pk} · 第 {self.finance.revision_no} 版，"
                           f"主营 {amount(self.finance.base_cost)}，销售 {amount(self.finance.sales_expense)}")
        result = {"id":self.version.pk, "project_name":self.version.project_name_snapshot, "period_month":self.month,
                  "income_basis":"；".join(income), "labor_basis":"、".join([*(f"#{pk}" for pk in self.labor),
                      *(f"利润提成归属单 #{pk}" for pk in self.commission_ids)]),
                  "expense_basis":"；".join(expense), "source_digest":self.digest,
                  "base_result_id":self.previous.pk if self.previous else None,
                  "source_issue":"；".join(self.issues) or "逐项核对成本分类及完整性"}
        for name, component in COMPONENTS.items():
            result[name] = ",".join(str(f.row.pk) for f in self.expenses if f.component == component)
        return result

    def calculation_inputs(self, data):
        """校验当前来源及全量用途，统一生成试算和确认的取数参数。"""
        if data["source_digest"] != self.digest or self.issues:
            raise ValidationError("；".join(self.issues) or "来源已变化，请刷新并重新核对。")
        if data["sales_treatment"] not in ("INCLUDE", "EXCLUDE"):
            raise ValidationError("请选择销售费用是否计入总成本。")
        by_id = {}
        for name, component in COMPONENTS.items():
            ids = data.get(name, [])
            if not isinstance(ids, list) or any(type(i) is not int or i <= 0 for i in ids):
                raise ValidationError("费用来源须为有效编号。")
            for pk in ids:
                if pk in by_id:
                    raise ValidationError("同一费用不可重复或跨科目采用。")
                by_id[pk] = component
        if set(by_id) != {f.row.pk for f in self.expenses} or any(
            f.component is not None and f.component != by_id[f.row.pk] for f in self.expenses
        ):
            raise ValidationError("请完整选入本月来源；付款报销费用须沿已核对的科目归类。")
        # 缺少薪资或经营口径的项目不能通过手工输入一个零值直接确认。
        labor, direct, shared = self.labor, [], []
        for f in self.expenses:
            if f.share_id:
                shared.append({"expense_allocation_id":f.share_id,"component_code":by_id[f.row.pk]})
            else:
                direct.append({"expense_input_id":f.row.pk,"component_code":by_id[f.row.pk]})
        return dict(project_id=self.version.project_id, project_version_id=self.version.pk, period_month=self.month,
                    settlement_feedback_ids=[r.pk for r in self.income], expense_sources=direct,
                    shared_expense_sources=shared, finance_input_id=self.finance.pk if self.finance else None,
                    complete_cost_components=list(COMPONENTS.values()), include_sales_expense=data["sales_treatment"] == "INCLUDE",
                    allocation_batch_id=labor[0], additional_labor_batch_ids=labor[1:])

    def close(self, data, actor_id):
        if data["cost_scope"] != "CHECKED":
            raise ValidationError("请确认费用来源已完整。")
        result = record_month_result(**self.calculation_inputs(data), reviewed_source_digest=self.digest,
                                     supersedes_id=data.get("base_result_id"), correction_reason=data.get("change_reason"),
                                     actor_id=actor_id)
        return confirm_month_result(result.pk, actor_id=actor_id)
