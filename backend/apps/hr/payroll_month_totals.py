"""按调用入口提供的可见工资范围，分人、月和币种汇总应发及实发。"""
from collections import defaultdict
from decimal import Decimal, localcontext
from functools import partial

from django.db.models import Q
from kit import money
from .payroll_filters import PAY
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
    totals, seen = collect_amounts(policy, scoped.filter(criteria).distinct(), by_id, wanted)
    # 两次查询之间若工资更正确认，不为旧行附上新单合计。
    changed = {month_key(row) for row in page if row.pk not in seen}
    for row in page:
        item, key = by_id[row.pk], month_key(row)
        if key not in changed and key in totals:
            for field in MONTH_FIELDS.keys() & item.keys():
                item[MONTH_FIELDS[field]] = totals[key][field]


def collect_amounts(policy, sources, by_id, wanted=None):
    """逐笔投影后分币种加总。隐藏或脱敏的一笔会遮盖该分组对应的金额合计。"""
    sums, withheld, visible, seen = defaultdict(Decimal), set(), defaultdict(set), set()
    loaders = {"gross_amount": partial(confirmed_payroll_amount, field="gross_amount"), "net_amount": confirmed_net_amount}
    with localcontext() as precision:
        precision.prec = 42
        for row in sources.iterator(chunk_size=200):
            key = month_key(row)
            fields = MONTH_FIELDS.keys() if wanted is None else wanted[key]
            source = by_id.get(row.pk)
            if source is None:
                source = policy.project(PAY, "view", row, dict.fromkeys(fields, "***"), plain_loaders=loaders)
            else:
                seen.add(row.pk)
            for field in fields:
                if field in source:
                    visible[key].add(field)
                amount = source.get(field)
                if amount is None or amount == "***":
                    withheld.add((key, field))
                else:
                    sums[key, field] += money.d(amount)
        totals = {key: {field: "***" if (key, field) in withheld else money.fmt(sums[key, field], 2)
                        for field in fields} for key, fields in visible.items()}
    return totals, seen


def calendar_totals(policy, sources, page, results):
    """日历选择了一个员工和一个月。所有币种共用该月范围，合计独立于所翻的明细页。"""
    if not page or not readable(policy, PAY, "currency_code"):
        return []
    by_id = {row.pk: item for row, item in zip(page, results, strict=True)}
    totals, _ = collect_amounts(policy, sources, by_id)
    return [{"currency_code": currency, **values} for (_, _, currency), values in sorted(totals.items())]
