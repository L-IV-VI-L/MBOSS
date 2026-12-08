"""公司经营月报采用的全项目结款、已确认月结、公司人工及原始费用。仅由受控出表服务调用。"""
from calendar import monthrange
from collections import defaultdict

from django.db.models import Q
from django.utils import timezone

from apps.hr.models import EmployeeMonthCost
from apps.pm.allocation_models import LaborAllocation, LaborAllocationBatch, LaborAllocationSource
from apps.pm.models import MonthResult, Project, SettlementFeedback
from apps.pm.month_result_models import MonthResultSource
from apps.pm.services.allocations import labor_batch_needs_review, labor_cost_needs_review
from apps.pm.services.close_review import month_versions
from apps.pm.services.finance_inputs import operating_settlements
from apps.pm.services.month_results import _latest_confirmed, month_result_source_reviews
from kit import money
from ..models import ReimbursementPaymentLine
from .expense_mappings import assigned_evidence, receipt_entity
from .manual_expenses import rows as manual_rows
from .monthly_expense_report import source_candidates
from .operating_expense_sources import normalized_voucher


COMPONENTS = {"BUSINESS_COST":"business_cost","LABOR_COST":"labor_cost",
              "MANAGEMENT_COST":"management_cost","SALES_COST":"sales_expense"}


def expenses(month):
    """使用费用月报的同一套按月选单、关联及科目规则，保留凭据以便核对房租和共享份额。"""
    manuals, payments = source_candidates(manual_rows().filter(confirmed_at__isnull=False,newer_confirmed=False),
        ReimbursementPaymentLine.objects.filter(approval__resource="finance.reimbursement"),month,"")
    by_manual, by_payment = defaultdict(list),defaultdict(list)
    for row in manuals.order_by("pk"):
        by_manual[normalized_voucher(row.entity_name)].append(row)
    for row in payments.order_by("pk"):
        by_payment[normalized_voucher(receipt_entity(row))].append(row)
    for key in sorted(by_manual.keys() | by_payment.keys()):
        origins = {("manual",r.pk):r for r in by_manual[key]}
        origins.update({("reimbursement",r.pk):r for r in by_payment[key]})
        selected = assigned_evidence(entity=key,period_month=month,manual_versions=by_manual[key],reimbursements=by_payment[key])
        for row in sorted(selected,key=lambda r:(r.source_kind,r.source_id)):
            yield row,origins[row.source_kind,row.source_id]


def portions(row, origin):
    """返回承担者及各自的原始份额。空置房归公司，待定房号和未分满的实付使本版待核。"""
    if row.bearer_code in ("PROJECT","DIRECT"):
        return [("project",row.project_id,row.original_amount)]
    if row.bearer_code=="ROOMS":
        if not isinstance(origin.rent_rooms,list) or not origin.rent_rooms or any(not isinstance(part,dict) or
                part.get("use") not in ("PROJECT","VACANT","PENDING") or "amount" not in part for part in origin.rent_rooms):
            return [("pending",None,row.original_amount)]
        return [({"PROJECT":"project","VACANT":"company","PENDING":"pending"}[room["use"]],
                 room.get("project_id"),money.d(room["amount"])) for room in origin.rent_rooms]
    if row.bearer_code=="SHARED":
        if not origin.allocation_id or not isinstance(origin.allocation.shares_snapshot,list) or any(
                not isinstance(part,dict) or type(part.get("project_id")) is not int or "amount" not in part
                for part in origin.allocation.shares_snapshot):
            return [("pending",None,row.original_amount)]
        shares = [("project",part["project_id"],money.d(part["amount"])) for part in origin.allocation.shares_snapshot]
        remaining = row.original_amount-sum((amount for _,_,amount in shares),money.ZERO)
        return shares+[("pending",None,remaining)] if remaining else shares
    return [("company" if row.bearer_code in ("COMPANY","DEPARTMENT") else "pending",None,row.original_amount)]


def project_sources(month, expense_projects):
    """取月内存续的项目，也收录结束后仍有结款或费用的项目。每个项目保留当月实际结款版本。"""
    incomes = defaultdict(list)
    for row in operating_settlements(SettlementFeedback.objects.all(),month).order_by("project_id","pk"):
        incomes[row.project_id].append({"id":row.pk,"revision":row.revision_no,"date":timezone.localdate(row.occurred_at).isoformat(),
            "amount":money.fmt(row.settlement_amount) if row.settlement_amount is not None else None})
    closed = {c.project_id:c for c in _latest_confirmed(MonthResult,("project_id","period_month"),period_month=month)}
    reviews = month_result_source_reviews([c.pk for c in closed.values()])
    lines = defaultdict(list)
    for source in MonthResultSource.objects.filter(result_id__in=[c.pk for c in closed.values()]).order_by("line_no"):
        lines[source.result_id].append(source)
    versions = {v.project_id:v for v in month_versions(month)}
    end = month.replace(day=monthrange(month.year,month.month)[1])
    active = Q(starts_on__lte=end) & (Q(ends_on__isnull=True) | Q(ends_on__gte=month))
    projects = Project.objects.filter(active | Q(pk__in=set(incomes)|set(closed)|expense_projects)).order_by("pk")
    for project in projects:
        close = closed.get(project.pk)
        income = incomes[project.pk]
        version = versions.get(project.pk)
        issues = []
        known = sum((money.d(x["amount"]) for x in income if x["amount"] is not None),money.ZERO)
        if not income or any(line["amount"] is None for line in income):
            issues.append("缺少已确认的最终结款金额")
        if not close:
            issues.append("项目月结待确认")
        else:
            issues.extend(item["message"] for item in reviews.get(close.pk,[]))
            settlements = {line.settlement_feedback_id for line in lines[close.pk] if line.settlement_feedback_id}
            if close.selected_income_amount!=known or settlements!={x["id"] for x in income}:
                issues.append("项目月结与本月有效结款不一致")
            if any(getattr(close,key) is None for key in COMPONENTS.values()):
                issues.append("项目月结尚缺完整成本范围")
        yield project.pk, {"project_id":project.pk,"name":version.project_name_snapshot if version else project.name,
            "department_id":version.department_id if version else project.department_id,
            "close_id":close.pk if close else None,"revision":close.revision_no if close else None,
            "income":money.fmt(known) if income and any(x["amount"] is not None for x in income) else None,
            "settlements":income,"issues":list(dict.fromkeys(issues))}, close, lines[close.pk] if close else []


def outside_project_labor(month):
    """部门承担的已确认分摊另计；未分配、没有批次或需复核的人工列入待办。仅展示批次合计。"""
    batches = LaborAllocationBatch.objects.filter(period_month=month,status_code="CONFIRMED").exclude(labor_batch_needs_review())
    sources = LaborAllocationSource.objects.filter(batch__in=batches)
    issues = []
    stale = set(sources.filter(labor_cost_needs_review()).values_list("pk",flat=True))
    if stale:
        issues.append("当月人工分摊采用的工资或社保版本待复核")
    active_costs = _latest_confirmed(EmployeeMonthCost,("employee_id","period_month"),period_month=month)
    if active_costs.exclude(pk__in=sources.values("employee_month_cost_id")).exists():
        issues.append("存在尚未确认分摊的人员成本")
    totals = defaultdict(lambda:money.ZERO)
    pending = defaultdict(lambda:money.ZERO)
    # 已经确认的批次有确切的未分配额。尚无确认批次、或分摊采用的工资已变，只冻结原因。
    unknown = list(issues)
    shares = LaborAllocation.objects.filter(source__in=sources.exclude(pk__in=stale),project__isnull=True).select_related("source")
    for line in shares.order_by("source__batch_id","pk"):
        amount = line.allocated_amount
        if line.destination_code=="DEPARTMENT":
            totals[line.source.batch_id] += amount
        elif amount:
            pending[line.source.batch_id] += amount
            issues.append(f"人工分摊批次 #{line.source.batch_id} 仍有待归属金额")
    pending_snapshot = {"batches":[{"batch_id":pk,"amount":money.fmt(value)} for pk,value in pending.items()],
                        "unknown":unknown}
    return [{"batch_id":pk,"amount":money.fmt(value)} for pk,value in totals.items()],list(dict.fromkeys(issues)),pending_snapshot
