"""经营及收入看板共用自然月、同品牌比较及逐月目标，金额沿用各自的原单口径。"""
from calendar import monthrange
from datetime import date
from decimal import localcontext
from django.db.models import Exists, F, OuterRef, Subquery
from django.utils import timezone
from kit import money
from ..budget_api import budgets
from ..models import MonthlyMetric, Project
from ..month_metric_filters import filter_metrics, metric_filters
from .month_results import _latest_confirmed
from .project_overview import gsv_completion_percent, project_versions_in_month
from .revenue_board import revenue_facts


def offset_month(month, delta):
    index = month.year * 12 + month.month - 1 + delta
    return date(index // 12, index % 12 + 1, 1)


def period_progress(start, end, today):
    """按北京时间自然日计至今日；历史期间 100%，未开始期间 0%。"""
    last = end.replace(day=monthrange(end.year, end.month)[1])
    total = (last - start).days + 1
    elapsed = max(0, min((today - start).days + 1, total))
    percent = gsv_completion_percent(money.d(elapsed), money.d(total))
    return {"days": total, "elapsed": elapsed, "percent": money.fmt(percent)}


def actuals(policy, kind, months, filters, report_fields):
    """返回每个项目月的可见实绩，保留重复结款、缺额和缺确认依据的未知状态。"""
    if kind == "income":
        criteria = {k if k == "project_status" else k+"__icontains":v for k,v in filters.items()}
        facts = revenue_facts(policy, months, report_fields, criteria)
        groups = {}
        for row in facts.only("pk","project_id","occurred_at","settlement_amount"):
            key = (timezone.localdate(row.occurred_at).replace(day=1), row.project_id)
            amount = groups.get(key, money.ZERO)
            groups[key] = None if amount is None or row.duplicate or row.settlement_amount is None else money.add(amount,row.settlement_amount)
        return groups
    rows = _latest_confirmed(MonthlyMetric, ("project_id","period_month")).filter(period_month__in=months)
    rows = filter_metrics(policy.scope("pm.month_metric","view").filter(rows), filters, metric_filters(policy))
    # 最终 GSV 是经理独立确认值；直播汇总被更正时，原月报仍可单独核对这个数。
    return {(month,pk):amount if (note or "").strip() else None for month,pk,amount,note in
            rows.values_list("period_month","project_id","final_gsv","gsv_confirmation_note")}


def board_progress(policy, kind, months, filters, report_fields):
    """按同一批项目月核对月度目标与上期，金额或分母不全的组合保留为待核。"""
    resource, target = ("pm.revenue_board","target_settlement") if kind=="income" else ("pm.month_metric","target_gsv")
    previous = [offset_month(m,-len(months)) for m in months]
    current = actuals(policy,kind,months,filters,report_fields)
    # 对标仍核对上期历史归属、同一查询与授权，两个期间共用项目编号。
    past = actuals(policy,kind,previous,filters,report_fields) if previous[0].year >= 1000 else {}
    source_resource = "finance.income" if kind=="income" else resource
    allowed_departments = policy.departments_with_access(resource,"view")
    source_departments = policy.departments_with_access(source_resource,"view")
    project_fields = {"project_name":"name", "department_name":"department_id", "project_status":"status_code"}
    project_departments = policy.departments_with_access("pm.project","view",
        plain_fields=("id", *(project_fields[key] for key in filters)))
    allowed_projects = policy.scope("pm.project","view").filter(Project.objects.all()).values("pk")
    targets = budgets().filter(pk=F("effective_id"),period_month__in=months,project_id__in=allowed_projects)
    targets = policy.scope("pm.monthly_target","view").filter(targets)
    plan = {(m,p):v for m,p,v in targets.values_list("period_month","project_id",target)}
    matched = set()
    for month in months:
        candidates = [project for when,project in plan if when==month]
        if not candidates:
            continue
        history = project_versions_in_month(month)
        latest = history.filter(project_id=OuterRef("project_id")).order_by("-effective_from_at", "-revision_no")
        versions = history.filter(project_id__in=candidates, pk=Subquery(latest.values("pk")[:1]),
                                  department_id__in=allowed_departments.values("pk")).filter(
                                      department_id__in=source_departments.values("pk")).filter(
                                      department_id__in=project_departments.values("pk"))
        for key,column in (("project_name","project_name_snapshot__icontains"),("department_name","department_name_snapshot__icontains"),
                           ("project_status","project_status_code")):
            if key in filters:
                versions=versions.filter(**{column:filters[key]})
        if "department_name" in filters:
            # 目标属于整个品牌月。月中转部门且没有分部门目标时，不把整月目标划给任一部门。
            transferred = history.filter(project_id=OuterRef("project_id")).exclude(department_id=OuterRef("department_id"))
            versions = versions.filter(~Exists(transferred))
        matched.update((month,p) for p in versions.values_list("project_id",flat=True))
    keys = sorted(set(current) | matched)

    def totals(entries):
        if not entries or None in entries:
            return None
        return money.sum_money(entries)

    def shown(value):
        if value is None:
            return None
        # 常规金额保留两位；GSV 来源金额可精确到百万分之一元。
        places = 6 if value != money.round_money(value) else 2
        return money.fmt(value, places)

    def snapshot(group):
        actuals_in_period = [current.get(key) for key in group]
        actual = totals(actuals_in_period)
        goals = [plan.get(key) if key in matched else None for key in group]
        target_total = totals(goals)
        missing_goals = sum(goal is None or goal <= 0 for goal in goals)
        ratio = gsv_completion_percent(actual, target_total) if not missing_goals else None
        comparison = totals([past.get((offset_month(month, -len(months)), project)) for month, project in group])
        change = None
        if actual is not None and comparison is not None:
            change = gsv_completion_percent(money.sub(actual, comparison), comparison)
        return {
            "actual": shown(actual), "target": shown(target_total), "completion": shown(ratio),
            "previous": shown(comparison), "change": shown(change), "project_months": len(group),
            "missing_actual": actuals_in_period.count(None), "missing_target": missing_goals,
        }

    with localcontext() as arithmetic:
        arithmetic.prec = 48
        return {
            **snapshot(keys), "time": period_progress(months[0], months[-1], timezone.localdate()),
            "prior_start": previous[0].isoformat()[:7], "prior_end": previous[-1].isoformat()[:7],
            "trend": [{"month": month.isoformat()[:7], **snapshot([key for key in keys if key[0] == month])}
                      for month in months],
        }
