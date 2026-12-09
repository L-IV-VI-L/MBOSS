"""经营费用月报的取数、按科目归集及原单追溯。财务按可见原单查看已核实金额和待核项。"""
from calendar import monthrange
from collections import defaultdict
from functools import lru_cache

from django.db.models import Q, Subquery

from apps.pm.models import Project, ProjectVersion
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from ..manual_expense_declaration import RESOURCE as MANUAL
from ..models import Reimbursement, ReimbursementPaymentLine
from .expense_mappings import ITEMS, assigned_evidence, receipt_entity
from .manual_expenses import rows as manual_rows
from .operating_expense_sources import normalized_voucher


REPORT = "finance.operating_expenses"
REIM = "finance.reimbursement"
MANUAL_FIELDS = ("entity_name","voucher_no","voucher_line","period_month","expense_subject","amount",
                 "bearer_code","project_id","department_id","revision_no","status_code","reimbursement_payment_id","operating_mapping")
CASH_FIELDS = ("company_name","payment_history","payment_line_id","payment_reference","paid_amount","paid_on",
               "approved_line_no","line_category_code","line_subcategory_code","project_id","assignment","operating_mapping")
ISSUES = {"approval_source_needs_review":"终审原行待核", "linked_payment_needs_review":"实付关联或项目份额待核",
          "expense_mapping_missing":"原科目待归类", "expense_bearer_pending":"承担方待确认",
          "same_voucher_needs_review":"手录与报销有相同的凭据号，待核对"}
BEARERS = {"PROJECT":"项目直接承担","DIRECT":"项目直接承担","SHARED":"项目共享","ROOMS":"按房号分摊",
           "COMPANY":"公司直接承担","DEPARTMENT":"部门承担","UNASSIGNED":"待核归属"}


def voucher_key(entity, voucher):
    name = normalized_voucher(entity) if isinstance(entity,str) else ""
    return name, normalized_voucher(voucher)


def source_candidates(manuals, payments, month, entity):
    """按月份取完整原单。跨月疑似同号或显式关联仅取有关行，其余月份仅读凭据标识。"""
    wanted = normalized_voucher(entity) if entity else None
    last = month.replace(day=monthrange(month.year,month.month)[1])
    predicates = (Q(period_month=month), Q(paid_on__range=(month,last)))
    manual_keys, cash_keys, manual_ids, cash_ids = set(),set(),set(),set()
    linked = set()
    fields = ("pk","entity_name","voucher_no","reimbursement_payment_id")
    cash_fields = ("pk","approval__snapshot__company_name","payment_reference")
    for pk,name,voucher,link in manuals.filter(predicates[0]).values_list(*fields).iterator():
        key = voucher_key(name,voucher)
        if wanted is None or key[0] == wanted:
            manual_ids.add(pk)
            manual_keys.add(key)
            if link:
                linked.add(link)
    for pk,name,voucher in payments.filter(predicates[1]).values_list(*cash_fields).iterator():
        key = voucher_key(name,voucher)
        if wanted is None or key[0] == wanted:
            cash_ids.add(pk)
            cash_keys.add(key)
    if cash_ids:
        for pk,name,voucher,link in manuals.exclude(predicates[0]).values_list(*fields).iterator():
            if link in cash_ids or voucher_key(name,voucher) in cash_keys:
                manual_ids.add(pk)
    if manual_ids:
        for pk,name,voucher in payments.exclude(predicates[1]).values_list(*cash_fields).iterator():
            if pk in linked or voucher_key(name,voucher) in manual_keys:
                cash_ids.add(pk)
    return (manuals.filter(pk__in=manual_ids).select_related("project","matched_allocation"),
            payments.filter(pk__in=cash_ids).select_related("approval","allocation","expense_input"))


def visible_evidence(policy, month, entity):
    """原单、当时和目前项目部门必须均允许查看实际用到的字段。只统计可见及可核实金额。"""
    from ..expense_mappings import read_access
    read_access(policy)
    scope = policy.scope(MANUAL,"view")
    manuals = scope.filter(manual_rows().filter(confirmed_at__isnull=False,newer_confirmed=False))
    claims = policy.scope(REIM,"view").filter(Reimbursement.objects.all())
    payments = ReimbursementPaymentLine.objects.filter(approval__resource=REIM,approval__object_id__in=Subquery(claims.values("pk")))
    manual_candidates, cash_candidates = source_candidates(manuals,payments,month,entity)

    @lru_cache(maxsize=None)
    def fields(code,dept):
        try:
            states = policy.read_fields(code,"view",Ownership(department_id=dept))
            return {key for key,value in states.items() if value=="PLAIN"}
        except PolicyDenied:
            return set()

    cash_by_entity = defaultdict(list)
    manuals_by_entity = defaultdict(list)
    for row in manual_candidates:
        departments = {row.department_id}
        if row.project_id:
            departments.add(row.project.department_id)
        if not all(set(MANUAL_FIELDS)<=fields(MANUAL,dept) for dept in departments):
            continue
        if row.bearer_code == "ROOMS":
            from .rent_rooms import readable
            if "rent_rooms" not in fields(MANUAL,row.department_id) or not readable(policy,row.rent_rooms):
                continue
        manuals_by_entity[normalized_voucher(row.entity_name)].append(row)

    cash_records = list(cash_candidates)
    claim_depts = dict(claims.filter(pk__in={p.approval.object_id for p in cash_records}).values_list("pk","department_id"))
    ids, versions = set(),set()
    all_targets = {}
    for payment in cash_records:
        targets, history = set(),set()
        snapshot = payment.approval.snapshot
        lines = snapshot.get("lines") if isinstance(snapshot,dict) else None
        if isinstance(lines,list):
            targets.update(line["project_id"] for line in lines if isinstance(line,dict)
                           and line.get("line_no")==payment.line_no and type(line.get("project_id")) is int)
        if payment.expense_input_id and payment.expense_input.project_id:
            targets.add(payment.expense_input.project_id)
        if payment.allocation_id:
            parts = payment.allocation.shares_snapshot
            if not isinstance(parts,list) or any(not isinstance(part,dict)
                    or type(part.get("project_id")) is not int
                    or type(part.get("project_version_id")) is not int for part in parts):
                continue
            for part in parts:
                targets.add(part["project_id"])
                history.add(part["project_version_id"])
        all_targets[payment.pk] = targets,history
        ids.update(targets)
        versions.update(history)
    current = dict(Project.objects.filter(pk__in=ids).values_list("pk","department_id"))
    frozen = dict(ProjectVersion.timeline.filter(pk__in=versions).values_list("pk","department_id"))
    for payment in cash_records:
        if payment.pk not in all_targets:
            continue
        targets,history = all_targets[payment.pk]
        if not targets.issubset(current) or not history.issubset(frozen):
            continue
        departments = {claim_depts[payment.approval.object_id]}
        snapshot = payment.approval.snapshot
        if isinstance(snapshot,dict) and type(snapshot.get("department_id")) is int:
            departments.add(snapshot["department_id"])
        departments.update(current[x] for x in targets)
        departments.update(frozen[x] for x in history)
        required = set(CASH_FIELDS)
        if payment.allocation_id:
            required.update(("share_amount","expense_allocation_id"))
        if all(required<=fields(REIM,dept) for dept in departments):
            cash_by_entity[normalized_voucher(receipt_entity(payment))].append(payment)
    receipts, originals = {},{}
    evidence = []
    for key in sorted(manuals_by_entity.keys() | cash_by_entity.keys()):
        cash = cash_by_entity[key]
        rows = manuals_by_entity[key]
        receipts.update((p.pk,p.approval.object_id) for p in cash)
        originals.update((row.pk,row) for row in rows)
        evidence.extend(assigned_evidence(entity=key,period_month=month,reimbursements=cash,manual_versions=rows))
    return evidence,receipts,originals


def monthly_report(policy, month, entity):
    evidence, receipts, originals = visible_evidence(policy,month,entity)
    totals = defaultdict(lambda:money.ZERO)
    by_bearer = defaultdict(lambda:money.ZERO)
    results = []
    for row in sorted(evidence,key=lambda r:(r.entity,r.source_kind,r.source_id)):
        if row.status == "confirmed":
            totals[row.item_code] += row.amount
            by_bearer[BEARERS[row.bearer_code]] += row.amount
        # 关联手录只使用已通过原单字段及项目范围检查的记录，避免逐笔补查或暴露受限凭据。
        linked = [originals[pk] for pk in row.linked_manual_ids if pk in originals]
        result = {"kind":row.source_kind,"source_id":row.source_id,
                  "original_id":receipts[row.source_id] if row.source_kind=="reimbursement" else row.source_id,
                  "entity":row.entity,"voucher":row.voucher,"line":row.voucher_line,"item_code":row.item_code,
                  "item_label":" · ".join(dict.fromkeys(ITEMS[row.item_code])) if row.item_code in ITEMS else "待归类",
                  "bearer":BEARERS[row.bearer_code],"original_amount":money.fmt(row.original_amount),
                  "used_amount":money.fmt(row.amount) if row.status=="confirmed" else None,
                  "status":row.status,"issues":[ISSUES.get(issue,issue) for issue in row.issues],
                  "mapping_id":row.mapping_id,"linked_manual_ids":[record.pk for record in linked],
                  "linked_manuals":[{"id":record.pk,"voucher":record.voucher_no,"line":record.voucher_line,
                                     "revision":record.revision_no,"amount":money.fmt(record.amount)} for record in linked]}
        results.append(result)
    known = [r for r in results if r["status"]=="confirmed"]
    return results,{"known_total":money.fmt(sum(totals.values(),money.ZERO)) if known else None,
        "confirmed_count":len(known),"pending_count":len(results)-len(known),
        "items":[{"code":k,"group":group,"name":name,"amount":money.fmt(totals[k])}
                 for k,(group,name) in ITEMS.items() if k in totals],
        "bearers":[{"name":k,"amount":money.fmt(v)} for k,v in by_bearer.items()]}
