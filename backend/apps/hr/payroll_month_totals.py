"""项目只用来选人。按稳定员工、所属月和币种汇总获准查看的有效实发工资。"""
from collections import defaultdict
from decimal import Decimal, localcontext

from django.db.models import Q
from kit import money
from .payroll_filters import PAY, readable_payroll_jobs
from .roster_filters import readable
from .services.payroll import confirmed_net_amount


def month_key(row):
    return row.employee_id, row.batch.period_month, row.currency_code


def add_month_totals(policy, scoped, page, results):
    """整月合计跨过分页及项目条件，单笔字段继续受行权限与敏感读取审计保护。"""
    if not page or not readable(policy, PAY, "currency_code"):
        return
    by_id = {row.pk: item for row, item in zip(page, results, strict=True)}
    keys = {month_key(row) for row in page if "net_amount" in by_id[row.pk]}
    if not keys:
        return
    criteria = Q()
    for employee_id, month, currency in keys:
        criteria |= Q(employee_id=employee_id, batch__period_month=month, currency_code=currency)
    sources = readable_payroll_jobs(scoped, policy).filter(criteria).distinct()
    totals, hidden, seen = defaultdict(Decimal), set(), set()
    with localcontext() as precision:
        precision.prec = 42
        for row in sources.iterator(chunk_size=200):
            key = month_key(row)
            source = by_id.get(row.pk)
            if source is not None:
                seen.add(row.pk)
            if source is None:
                source = policy.project(PAY, "view", row, {"net_amount": "***"},
                                        plain_loaders={"net_amount": confirmed_net_amount})
            amount = source.get("net_amount")
            # 一个可见来源的金额被隐藏或脱敏时，不给出可反推分项的合计。
            if amount is None or amount == "***":
                hidden.add(key)
            else:
                totals[key] += money.d(amount)
    # 两次查询之间若工资更正确认，旧单的页面等待刷新，不能给它拼上新单合计。
    changed = {month_key(row) for row in page if row.pk not in seen}
    for row in page:
        item = by_id[row.pk]
        key = month_key(row)
        if "net_amount" in item and key in keys and key not in changed:
            with localcontext() as precision:
                precision.prec = 42
                item["employee_month_net"] = "***" if key in hidden else money.fmt(totals[key], 2)
