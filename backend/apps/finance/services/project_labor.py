"""按确认月结的部门及字段授权核对 HR 人工和收入，汇总同范围人工占比。"""
from functools import lru_cache
from itertools import islice

from apps.pm.models import MonthResult
from apps.pm.services.month_results import _latest_confirmed, month_result_review_payload, month_result_source_reviews
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money


REPORT = "finance.project_labor"
SOURCE = "pm.month_result"
AMOUNTS = ("selected_income_amount", "labor_cost")


def visible_month_results(policy, month):
    """先选每个项目当月的最新确认版，再按报表和来源的冻结部门限制可见范围。"""
    records = _latest_confirmed(MonthResult, ("project_id", "period_month"), period_month=month)
    for code in (REPORT, SOURCE):
        policy.require_query_fields(code, "view", ("period_month",))
        records = policy.scope(code, "view").filter(records)
    return records.select_related("project_version", "project").order_by("project_id", "pk")


def _figures(amounts, visible):
    """收入为零、金额待复核或权限受限时，不据此推算占比。"""
    result = {key: None if value is None else money.fmt(value)
              for key, value in amounts.items() if visible[key]}
    if visible["labor_percent"]:
        labor, income = amounts["labor_cost"], amounts["selected_income_amount"]
        result["labor_percent"] = None
        if labor is not None and income is not None and income != 0:
            result["labor_percent"] = money.fmt(money.div(money.mul(labor, 100), income))
    return result


def labor_report_rows(policy, records, page_ids):
    """全月合计与分页独立。仅在所有可见项目都允许查阅某项金额时提供该项合计。"""
    @lru_cache(maxsize=None)
    def states(code, department_id):
        try:
            return policy.read_fields(code, "view", Ownership(department_id=department_id))
        except PolicyDenied:
            return {}

    page = []
    totals = dict.fromkeys(AMOUNTS, money.ZERO)
    all_visible = dict.fromkeys((*AMOUNTS, "labor_percent"), True)
    iterator = records.iterator(chunk_size=100)
    while batch := list(islice(iterator, 100)):
        reviews = month_result_source_reviews([row.pk for row in batch])
        for row in batch:
            department_id = row.project_version.department_id
            target, source = states(REPORT, department_id), states(SOURCE, department_id)
            readable = {key: target.get(key) == source.get(key) == "PLAIN" for key in AMOUNTS}
            readable["labor_percent"] = all(readable.values()) and target.get("labor_percent") == "PLAIN"
            review = month_result_review_payload(row, reviews.get(row.pk, []))
            values = {key: None if key in review["source_review_fields"] else getattr(row, key)
                      for key in AMOUNTS}
            for key, visible in readable.items():
                all_visible[key] &= visible
            for key in AMOUNTS:
                if readable[key] and totals[key] is not None:
                    totals[key] = None if values[key] is None else money.add(totals[key], values[key])
            if row.pk not in page_ids:
                continue
            item = {"id": row.pk, **_figures(values, readable)}
            if (target.get("project_name") == source.get("project_id") == "PLAIN"
                    and states("pm.project", row.project.department_id).get("name") == "PLAIN"):
                item["project_name"] = row.project_version.project_name_snapshot
            if target.get("revision_no") == source.get("revision_no") == "PLAIN":
                item["revision_no"] = row.revision_no
            if target.get("requires_source_review") == source.get("requires_source_review") == "PLAIN":
                item["requires_source_review"] = review["requires_source_review"]
            page.append(item)
    return page, _figures(totals, all_visible) if page_ids else {}
