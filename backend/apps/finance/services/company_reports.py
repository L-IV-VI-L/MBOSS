"""全项目月报按实际结款月出表。已出版本不可覆盖，费用原单只补入项目月结尚未包含的金额。"""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.infra.api.pagination import report_snapshot
from apps.rbac.services.control import control_transaction
from kit import money
from ..models import CompanyOperatingReport
from . import company_month_sources as sources
from .expense_mappings import ITEMS
from .monthly_expense_report import ISSUES


BASE_ITEM = {"business_cost":"BUSINESS_COST","labor_cost":"LABOR_COST","management_cost":"PROJECT_MANAGEMENT","sales_expense":"PROJECT_SALES"}
REPORT_ITEMS = {**ITEMS,"PROJECT_MANAGEMENT":("管理费用","月结未细分"),"PROJECT_SALES":("销售费用","月结未细分")}


def previous_month(today):
    return (today.replace(day=1)-timedelta(days=1)).replace(day=1)


def build(month):
    """先列出月结成本，再以原单和项目份额核对科目；公司直接支出及部门人工另行登记。"""
    expenses = []
    projects_with_expense = set()
    for row,original in sources.expenses(month):
        parts = defaultdict(lambda:money.ZERO)
        for bearer,project_id,amount in sources.portions(row,original):
            parts[bearer,project_id] += amount
            if project_id:
                projects_with_expense.add(project_id)
        expenses.append((row,original,parts))

    projects, adopted = {},{}
    items = defaultdict(lambda:money.ZERO)
    known_income = money.ZERO
    for pk,item,close,lines in sources.project_sources(month,projects_with_expense):
        base = money.ZERO
        if item["income"] is not None:
            known_income += money.d(item["income"])
        if close:
            for field,code in BASE_ITEM.items():
                amount = getattr(close,field)
                if amount is not None:
                    items[code] += amount
                    base += amount
            for line in lines:
                if line.expense_input_id and line.used_amount is not None and getattr(close,sources.COMPONENTS[line.component_code]) is not None:
                    adopted[pk,line.expense_input_id,line.expense_allocation_id] = (line.used_amount,sources.COMPONENTS[line.component_code])
        item.update(close_cost=money.fmt(base) if close else None,additional_cost=money.ZERO)
        projects[pk] = item

    company = money.ZERO
    receipts,issues = [],[]
    for row,original,parts in expenses:
        entry = {"kind":row.source_kind,"id":row.source_id,"original_id":original.approval.object_id if row.source_kind=="reimbursement" else row.source_id,
            "department_id":row.department_id,"bearer":row.bearer_code,"source_revision":row.revision_no,
            "entity":row.entity,"voucher":row.voucher,"line":row.voucher_line,"item":row.item_code,
            "amount":money.fmt(row.original_amount),"mapping_id":row.mapping_id,"related_manual_ids":list(row.linked_manual_ids),
            "project_cost_id":row.project_expense_input_id,"allocation_id":row.project_allocation_id,"shares":[],
            "issues":[ISSUES.get(code,code) for code in row.issues]}
        receipts.append(entry)
        if row.status!="confirmed":
            continue
        for (bearer,pk),amount in parts.items():
            # 冻结该份额是否真正进入经营成本，避免历史钻取把待复核凭据算进项目。
            share = {"bearer":bearer,"project_id":pk,"amount":money.fmt(amount),"adopted_in_close":False,"included":False}
            entry["shares"].append(share)
            if bearer=="pending":
                entry["issues"].append("凭据仍有待分配份额")
                continue
            if bearer=="company":
                company += amount
            else:
                project = projects.get(pk)
                if not project:
                    entry["issues"].append("项目归属待核对")
                    continue
                used = adopted.get((pk,row.project_expense_input_id,row.project_allocation_id))
                if used:
                    if used[0]!=amount:
                        entry["issues"].append("财务份额与项目月结所用金额有变化")
                        continue
                    # 月结合计已包含该费用，只从原月结科目移入财务报表的有效科目。
                    items[BASE_ITEM[used[1]]] -= amount
                    share["adopted_in_close"] = True
                elif row.project_expense_input_id and row.item_code not in ("FINANCIAL_INTEREST","HANDLING_FEE","TAX_SURCHARGE","NON_OPERATING"):
                    entry["issues"].append("费用或分摊待项目月结核对")
                    continue
                else:
                    project["additional_cost"] += amount
            share["included"] = True
            items[row.item_code] += amount

    labor_rows,labor_issues,pending_labor = sources.outside_project_labor(month)
    company_labor = sum((money.d(line["amount"]) for line in labor_rows),money.ZERO)
    if labor_rows:
        items["LABOR_COST"] += company_labor
    issues.extend(labor_issues)
    if not projects and not expenses and not labor_rows:
        issues.append("当月没有可核对的项目或公司原单")
    elif not projects:
        issues.append("当月只有公司支出，尚无项目结款或月结可核对")
    for project in projects.values():
        project["additional_cost"] = money.fmt(project["additional_cost"])
    project_cost = sum((money.d(p["close_cost"] or "0")+money.d(p["additional_cost"]) for p in projects.values()),money.ZERO)
    total = project_cost+company+company_labor
    has_cost = bool(labor_rows) or any(p["close_cost"] is not None for p in projects.values()) or any(r["shares"] for r in receipts)
    ready = bool(projects) and not (issues or any(p["issues"] for p in projects.values()) or any(r["issues"] for r in receipts))
    after = known_income-total if ready else None
    non_operating = items.get("NON_OPERATING",money.ZERO)
    return {"period_month":month.isoformat()[:7],"status":"READY" if ready else "PENDING","issues":issues,
        "summary":{"income":money.fmt(known_income) if any(p["income"] is not None for p in projects.values()) else None,
            "project_cost":money.fmt(project_cost),"company_expense":money.fmt(company),"company_labor":money.fmt(company_labor),
            "known_cost":money.fmt(total) if has_cost else None,"non_operating":money.fmt(non_operating),
            "profit_before_non_operating":money.fmt(after+non_operating) if ready else None,
            "profit_after_non_operating":money.fmt(after) if ready else None,
            "labor_percent":money.fmt(items.get("LABOR_COST",money.ZERO)*100/known_income) if ready and known_income else None},
        "items":[{"code":code,"group":group,"label":label,"amount":money.fmt(items[code])} for code,(group,label) in REPORT_ITEMS.items()
                 if code in items and (code in ITEMS or items[code])],
        "projects":list(projects.values()),"expenses":receipts,"labor":labor_rows,"_pending_labor":pending_labor}


def report_payload(snapshot):
    """保持经营月报原有对外字段，成本拆分的权限依据只供服务内部使用。"""
    projects = [{k:v for k,v in p.items() if k!="department_id"} for p in snapshot["projects"]]
    expenses = []
    for entry in snapshot["expenses"]:
        value = {k:v for k,v in entry.items() if k not in ("bearer","department_id","source_revision")}
        value["shares"] = [{k:v for k,v in s.items() if k!="included"} for s in entry["shares"]]
        expenses.append(value)
    return {**{k:v for k,v in snapshot.items() if k!="_pending_labor"},"projects":projects,"expenses":expenses}


def same_as_legacy(snapshot, current):
    """首次升级仅增补追溯字段时，保留来源相同的既有月报版本。"""
    return "_pending_labor" not in snapshot and report_payload(snapshot) == report_payload(current)


def archive(month, *, actor=None, reason="月初自动出表", expected=None, authorize=None):
    """自动首版只运行一次。财务重算须核对当前版本，原单无变化时返回原版。"""
    if month.day!=1 or month>previous_month(timezone.localdate()):
        raise ValidationError("请选择已经结束的经营月份。")
    with report_snapshot(), control_transaction():
        if authorize:
            authorize()
        latest = CompanyOperatingReport.objects.filter(period_month=month).order_by("-revision_no").first()
        version = latest.revision_no if latest else 0
        if actor is None and latest:
            return latest,False
        replay = (latest is not None and expected==version-1 and latest.created_by_id==getattr(actor,"pk",None)
                  and latest.reason==reason)
        if actor is not None and expected!=version and not replay:
            raise ValidationError("该月已出新版，请刷新后重新核对。")
        data = build(month)
        digest = sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
        if latest and (digest==latest.source_digest or same_as_legacy(latest.snapshot,data)):
            return latest,False
        if replay:
            raise ValidationError("来源已变化，请刷新后重新核对。")
        row = CompanyOperatingReport.objects.create(period_month=month,revision_no=version+1,source_digest=digest,
            snapshot=data,reason=reason,created_by=actor,updated_by=actor)
        return row,True


def generate_due(today=None):
    """按北京时间月初生成上月，停机后从上次出表月补到上月，已有各版均保留。"""
    target = previous_month(today or timezone.localdate())
    first = CompanyOperatingReport.objects.order_by("created_at","pk").values_list("created_at",flat=True).first()
    # 起点取功能首次实际出表时间，为历史月份补报不会把系统上线前的月份全部补成空表。
    month = min(target,previous_month(timezone.localdate(first))) if first else target
    existing = set(CompanyOperatingReport.objects.filter(period_month__range=(month,target)).values_list("period_month",flat=True))
    generated = []
    while month<=target:
        if month not in existing:
            row,created = archive(month)
            if created:
                generated.append(row.pk)
        month = (month.replace(day=28)+timedelta(days=4)).replace(day=1)
    return generated
