"""按项目选人后，用同一批有效工资单按月分别汇总授权的综合收入和实发。"""
from collections import defaultdict
from decimal import Decimal, localcontext
from functools import partial

from django.db.models import Q
from kit import money
from .payroll_filters import PAY, readable_payroll_jobs
from .roster_filters import readable
from .services.payroll import confirmed_net_amount, confirmed_payroll_amount


MONTH_FIELDS = {"gross_amount": "employee_month_gross", "net_amount": "employee_month_net"}


def month_key(row):
    return row.employee_id, row.batch.period_month, row.currency_code


def add_month_totals(policy, scoped, page, results):
    """整月合计跨过分页及项目条件，单笔字段继续受行权限与敏感读取审计保护。"""
    if not page or not readable(policy, PAY, "currency_code"):
        return
    by_id = {row.pk: item for row, item in zip(page, results, strict=True)}
    wanted = defaultdict(set)
    for row in page:
        fields = MONTH_FIELDS.keys() & by_id[row.pk].keys()
        if fields:
            wanted[month_key(row)].update(fields)
    if not wanted:
        return
    criteria = Q()
    for employee_id, month, currency in wanted:
        criteria |= Q(employee_id=employee_id, batch__period_month=month, currency_code=currency)
    sources = readable_payroll_jobs(scoped, policy).filter(criteria).distinct()
    totals, hidden, seen = defaultdict(Decimal), set(), set()
    loaders = {"gross_amount": partial(confirmed_payroll_amount, field="gross_amount"), "net_amount": confirmed_net_amount}
    with localcontext() as precision:
        precision.prec = 42
        for row in sources.iterator(chunk_size=200):
            key = month_key(row)
            source = by_id.get(row.pk)
            if source is not None:
                seen.add(row.pk)
            if source is None:
                source = policy.project(PAY, "view", row, dict.fromkeys(wanted[key], "***"), plain_loaders=loaders)
            for field in wanted[key]:
                amount = source.get(field)
                # 每项独立授权；任何一笔被遮盖时，该项的整月合计也必须遮盖。
                if amount is None or amount == "***":
                    hidden.add((key, field))
                else:
                    totals[key, field] += money.d(amount)
    # 两次查询之间若工资更正确认，旧单的页面等待刷新，不能给它拼上新单合计。
    changed = {month_key(row) for row in page if row.pk not in seen}
    for row in page:
        item = by_id[row.pk]
        key = month_key(row)
        if key in changed:
            continue
        with localcontext() as precision:
            precision.prec = 42
            for field, total_field in MONTH_FIELDS.items():
                if field in item:
                    item[total_field] = "***" if (key, field) in hidden else money.fmt(totals[key, field], 2)
