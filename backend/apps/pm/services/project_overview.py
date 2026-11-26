"""提供经营看板及同一业务月品牌对比的已确认来源。"""

from calendar import monthrange
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from apps.pm.models import ConfirmationStatus, MonthlyMetric, MonthlyTarget, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult
from apps.pm.services.allocation_balances import get_month_unassigned_balances
from apps.pm.services.month_results import _latest_confirmed, month_result_review_payload, month_result_source_reviews
from kit.money import sum_money


SUMMARY_METRICS = {
    "gmv": None, "gsv": None, "gsv_target": None, "income": "selected_income_amount",
    "total_cost": "total_cost", "profit": "profit_amount",
}
MAX_TREND_MONTHS = 12
MAX_AGENCY_PROJECTS = 500
MONTH_RESULT_METRICS = {"income": "selected_income_amount", "profit": "profit_amount"}
AGENCY_METRICS = {**MONTH_RESULT_METRICS, "total_cost": "total_cost"}


def latest_project_rows(query):
    """每个品牌按修订号取最新一行，确认状态由调用方指定。"""
    newest = query.filter(project_id=OuterRef("project_id")).order_by("-revision_no").values("pk")[:1]
    return {row.project_id: row for row in query.filter(pk=Subquery(newest)).order_by()}


def project_versions_in_month(period_month):
    """读取与北京时间业务月有交集的品牌属性版本。"""
    return _project_versions_in_range(period_month, period_month)


def _project_versions_in_range(start_month, end_month):
    zone = timezone.get_default_timezone()
    start = datetime.combine(start_month, time.min, tzinfo=zone)
    end = datetime.combine(_month_last_day(end_month), time.max, tzinfo=zone)
    return ProjectVersion.timeline.filter(effective_from_at__lte=end).filter(
        Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=start),
    )


def _month_last_day(period_month):
    return period_month.replace(day=monthrange(period_month.year, period_month.month)[1])


def gsv_completion_percent(actual, target):
    """只计算具有确认值及正数目标的品牌月 GSV 完成率。"""
    if actual is None or target is None or target <= 0:
        return None
    with localcontext() as calculation:
        calculation.prec = 48
        return (actual / target * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _gmv_item(metric, *, active=True):
    """定位确切月报来源，当前确认版失效时只保留来源和复核状态。"""
    if not active or metric is None:
        return {"gmv": None, "gmv_status": "MISSING" if active else "OUTSIDE_PERIOD", "gmv_source": None}
    no_live_invalidated = metric.no_live_invalidated_at is not None
    live_fact_invalidated = metric.live_fact_invalidated_at is not None
    needs_review = no_live_invalidated or live_fact_invalidated
    amount = None if needs_review else metric.total_gmv
    return {
        "gmv": amount, "gmv_status": "NEEDS_REVIEW" if needs_review else "MISSING" if amount is None else "CONFIRMED",
        "gmv_source": {
            "id": metric.pk, "revision_no": metric.revision_no, "source_system_code": metric.source_system_code,
            "source_record_key": metric.source_record_key, "source_version_key": metric.source_version_key,
            "source_line_key": metric.source_line_key, "no_live_invalidated": no_live_invalidated,
            "live_fact_invalidated": live_fact_invalidated,
        },
    }


def _project_month_item(version, metric, target, result, reviews):
    actual = metric.final_gsv if metric else None
    goal = target.target_gsv if target else None
    review = month_result_review_payload(result, reviews)
    fields = review["source_review_fields"]
    return {
        "id": version.project_id, "project_name": version.project_name_snapshot, "project_code": version.project.project_code,
        "department_name": version.department_name_snapshot, "health_code": version.health_code,
        "gsv": actual, "gsv_target": goal, "gsv_progress": gsv_completion_percent(actual, goal),
        "metric_revision": metric.revision_no if metric else None, "target_revision": target.revision_no if target else None,
        "result_revision": result.revision_no if result else None,
        "income": result.selected_income_amount if result and "selected_income_amount" not in fields else None,
        "total_cost": result.total_cost if result and "total_cost" not in fields else None,
        "profit": result.profit_amount if result and "profit_amount" not in fields else None,
        **_gmv_item(metric),
        **review,
    }


def _metric_coverage(items, metric, review_field, is_capped):
    confirmed, missing_count, stale_count = [], 0, 0
    for item in items:
        amount = item[metric]
        if item.get(f"{metric}_status") == "NEEDS_REVIEW" or (
            review_field is not None and review_field in item["source_review_fields"]
        ):
            stale_count += 1
        elif amount is None:
            missing_count += 1
        else:
            confirmed.append(amount)
    with localcontext() as calculation:
        calculation.prec = 48
        subtotal = sum_money(confirmed) if confirmed else None
    return {
        "total": subtotal if not (is_capped or missing_count or stale_count) else None,
        "confirmed_subtotal": subtotal, "confirmed_count": len(confirmed),
        "missing_count": missing_count, "stale_count": stale_count, "zero_count": sum(amount == 0 for amount in confirmed),
    }


def _completion_coverage(items, metrics, is_capped):
    positive = sum(item["gsv_target"] is not None and item["gsv_target"] > 0 for item in items)
    invalid = sum(item["gsv_target"] is not None and item["gsv_target"] < 0 for item in items)
    goal, actual = metrics["gsv_target"], metrics["gsv"]
    eligible = sum(item["gsv_progress"] is not None for item in items)
    blocking_states = (
        (is_capped, "CAPPED"), (not items, "NO_ROWS"), (goal["missing_count"], "TARGET_MISSING"),
        (invalid, "TARGET_INVALID"), (goal["zero_count"], "TARGET_ZERO"), (actual["missing_count"], "ACTUAL_MISSING"),
    )
    status = next((code for blocked, code in blocking_states if blocked), "COMPLETE")
    # 只有整个筛选范围使用同一批完整分子和正数分母时才给出整体完成率。
    value = gsv_completion_percent(actual["total"], goal["total"]) if status == "COMPLETE" else None
    return {
        "value": value, "status_code": status, "eligible_count": eligible, "target_positive_count": positive,
        "target_missing_count": goal["missing_count"], "target_zero_count": goal["zero_count"],
        "target_invalid_count": invalid, "actual_missing_count": actual["missing_count"],
    }


def get_project_month_overview(*, period_month, row_limit, department_id=None, project_id=None):
    """按同一品牌、业务月和历史部门投影明细及可核对的合计。"""
    if type(period_month) is not date or period_month.day != 1:
        raise ValidationError("请选择有效的业务月。")
    versions = latest_project_rows(project_versions_in_month(period_month).select_related("project"))
    departments = {row.department_id: row.department_name_snapshot for row in versions.values()}
    eligible = [
        row for row in versions.values() if (department_id is None or row.department_id == department_id)
        and (project_id is None or row.project_id == project_id)
    ]
    chosen = sorted(eligible, key=lambda row: (row.project_name_snapshot, row.pk))[:row_limit]
    scope = {"project_id__in": [row.project_id for row in chosen], "period_month": period_month,
             "status_code": ConfirmationStatus.CONFIRMED}
    metrics = latest_project_rows(MonthlyMetric.objects.filter(**scope))
    targets = latest_project_rows(MonthlyTarget.objects.filter(**scope))
    results = latest_project_rows(MonthResult.objects.filter(**scope))
    reviews = month_result_source_reviews([row.pk for row in results.values()])
    items = []
    for row in chosen:
        metric, target, result = (records.get(row.project_id) for records in (metrics, targets, results))
        items.append(_project_month_item(row, metric, target, result, reviews.get(result.pk, []) if result else []))
    is_capped = len(eligible) > len(items)
    coverage = {metric: _metric_coverage(items, metric, review_field, is_capped)
                for metric, review_field in SUMMARY_METRICS.items()}
    return {
        "items": items,
        "departments": [{"id": key, "name": name} for key, name in sorted(departments.items(), key=lambda item: (item[1], item[0]))],
        "summary": {
            "period_month": period_month, "department_id": department_id, "project_id": project_id,
            "matched_count": len(eligible), "returned_count": len(items), "is_capped": is_capped,
            "metrics": coverage, "gsv_completion": _completion_coverage(items, coverage, is_capped),
        },
    }


def _business_months(start_month, end_month):
    if any(type(month) is not date or month.day != 1 for month in (start_month, end_month)):
        raise ValidationError("起止月份须使用当月第一天。")
    first, last = (month.year * 12 + month.month - 1 for month in (start_month, end_month))
    if not 0 <= last - first < MAX_TREND_MONTHS:
        raise ValidationError(f"请选择顺序正确且最多 {MAX_TREND_MONTHS} 个月的范围。")
    for index in range(first, last + 1):
        year, zero_based_month = divmod(index, 12)
        yield date(year, zero_based_month + 1, 1)


def get_project_gmv_trend(*, project_id, start_month, end_month):
    """按单品牌查询连续月份的已确认 GMV，逐月沿用历史部门归属。"""
    months = list(_business_months(start_month, end_month))
    project = Project.objects.filter(pk=project_id).first()
    if project is None:
        return None
    versions = list(_project_versions_in_range(start_month, end_month).filter(project_id=project.pk).order_by("-revision_no"))
    confirmed = MonthlyMetric.objects.filter(
        project_id=project.pk, period_month__range=(start_month, end_month), status_code=ConfirmationStatus.CONFIRMED,
    )
    newest = confirmed.filter(period_month=OuterRef("period_month")).order_by("-revision_no").values("pk")[:1]
    metrics = {row.period_month: row for row in confirmed.filter(pk=Subquery(newest))}
    zone = timezone.get_default_timezone()
    items = []
    for month in months:
        last_day = _month_last_day(month)
        start = datetime.combine(month, time.min, tzinfo=zone)
        end = datetime.combine(last_day, time.max, tzinfo=zone)
        version = next((row for row in versions if row.effective_from_at <= end and (
            row.effective_to_at is None or row.effective_to_at > start
        )), None)
        active = version is not None and project.starts_on <= last_day and (project.ends_on is None or project.ends_on >= month)
        items.append({
            "period_month": month, "project_name": version.project_name_snapshot if active else None,
            "department_id": version.department_id if active else None,
            "department_name": version.department_name_snapshot if active else None,
            **_gmv_item(metrics.get(month), active=active),
        })
    return {"project_id": project.pk, "project_code": project.project_code, "project_name": project.name,
            "start_month": start_month, "end_month": end_month, "items": items}


def _month_result_scope(month, project_ids=None):
    """先取当前确认版，再以其冻结的项目属性决定归属和筛选。"""
    results = _latest_confirmed(MonthResult, ("project_id", "period_month"), period_month=month)
    # 排除已有确认月结的品牌，避免把同月调部门后的属性计作另一条未确认月结。
    versions = project_versions_in_month(month).filter(
        project__starts_on__lte=_month_last_day(month),
    ).filter(Q(project__ends_on__isnull=True) | Q(project__ends_on__gte=month))
    if project_ids is not None:
        results = results.filter(project_id__in=project_ids)
        versions = versions.filter(project_id__in=project_ids)
    versions = versions.exclude(project_id__in=results.values("project_id")).select_related("project")
    rows = [(version, None) for version in latest_project_rows(versions).values()]
    rows.extend((result.project_version, result.pk) for result in results.only(
        "pk", "project_version", "project_version__project__project_code", "project_version__project_name_snapshot",
        "project_version__department_id", "project_version__department_name_snapshot", "project_version__grade_code",
        "project_version__project_status_code",
    ).select_related("project_version__project"))
    return rows


def _result_series_item(month, version, result, reviews, metrics=MONTH_RESULT_METRICS):
    item = {
        "period_month": month, "project_id": version.project_id, "project_code": version.project.project_code,
        "project_name": version.project_name_snapshot, "department_id": version.department_id,
        "department_name": version.department_name_snapshot, "project_status_code": version.project_status_code,
        "grade_code": version.grade_code, "project_version_id": version.pk,
        "attribution_code": "FROZEN_RESULT" if result else "MONTH_PROJECT_VERSION",
        "result_id": result.pk if result else None, "result_revision": result.revision_no if result else None,
        "result_basis_code": result.result_basis_code if result else None,
        **month_result_review_payload(result, reviews),
    }
    for code, field in metrics.items():
        stale = field in item["source_review_fields"]
        amount = getattr(result, field) if result and not stale else None
        item[code] = amount
        item[f"{code}_status"] = "NEEDS_REVIEW" if stale else "MISSING" if amount is None else "CONFIRMED"
    return item


def _series_coverage(items, matched_count):
    is_capped = len(items) < matched_count
    return {
        "matched_count": matched_count, "returned_count": len(items), "is_capped": is_capped,
        "metrics": {code: _metric_coverage(items, code, field, is_capped) for code, field in MONTH_RESULT_METRICS.items()},
    }


def get_agency_month_overview(*, period_month, project_ids, page=1, page_size=100):
    """按明确项目集汇总当月有效月结，完整范围的金额独立于明细分页。"""
    if type(period_month) is not date or period_month.day != 1:
        raise ValidationError("请选择有效的业务月。")
    if not isinstance(project_ids, (tuple, list)) or not 1 <= len(project_ids) <= MAX_AGENCY_PROJECTS or any(
        type(identifier) is not int or not 1 <= identifier <= 2**63 - 1 for identifier in project_ids
    ) or len(set(project_ids)) != len(project_ids):
        raise ValidationError("请选择有效且不重复的代运营项目。")
    if Project.objects.filter(pk__in=project_ids).count() != len(project_ids):
        raise ValidationError("请重新选择存在的品牌项目。")
    if type(page) is not int or not 1 <= page <= 2**31 - 1 or type(page_size) is not int or page_size < 1:
        raise ValidationError("请选择有效的页码及分页大小。")

    scope = sorted(
        _month_result_scope(period_month, project_ids), key=lambda pair: (pair[0].project_name_snapshot, pair[0].project_id),
    )
    results = MonthResult.objects.in_bulk({result_id for _, result_id in scope if result_id is not None})
    reviews = month_result_source_reviews(results.keys())
    items = [
        {"id": version.project_id, **_result_series_item(
            period_month, version, results.get(result_id), reviews.get(result_id, []), AGENCY_METRICS,
        )}
        for version, result_id in scope
    ]
    metrics = {code: _metric_coverage(items, code, field, False) for code, field in AGENCY_METRICS.items()}
    income, profit = metrics["income"]["total"], metrics["profit"]["total"]
    margin = None
    if income and profit is not None:
        with localcontext() as calculation:
            calculation.prec = 48
            margin = (profit / income * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    offset = (page - 1) * page_size
    page_items = items[offset:offset + page_size]
    return {
        "items": page_items,
        "summary": {
            "period_month": period_month, "project_ids": sorted(project_ids), "matched_count": len(items),
            "returned_count": len(page_items), "page": page, "page_size": page_size,
            "metrics": metrics, "profit_margin_percent": margin,
        },
        "unassigned": get_month_unassigned_balances(period_month),
    }


def get_month_result_series(*, start_month, end_month, row_limit, project_id=None, department_id=None,
                            project_status_code=None, grade_code=None):
    """按同一筛选范围返回品牌月、金额覆盖及逐月趋势。"""
    if project_status_code is not None and project_status_code not in Project.Status.values:
        raise ValidationError("请选择已登记的项目状态。")
    months = list(_business_months(start_month, end_month))
    departments, grades, matched_by_month, selected = {}, set(), {}, []
    for month in months:
        eligible = []
        for version, result_id in _month_result_scope(month):
            departments[version.department_id] = version.department_name_snapshot
            if version.grade_code:
                grades.add(version.grade_code)
            if (
                (project_id is None or version.project_id == project_id)
                and (department_id is None or version.department_id == department_id)
                and (project_status_code is None or version.project_status_code == project_status_code)
                and (grade_code is None or version.grade_code == grade_code)
            ):
                eligible.append((version, result_id))
        matched_by_month[month] = len(eligible)
        eligible.sort(key=lambda pair: (pair[0].project_name_snapshot, pair[0].project_id))
        selected.extend((month, *pair) for pair in eligible[:max(0, row_limit - len(selected))])

    results = MonthResult.objects.in_bulk({result_id for _, _, result_id in selected if result_id is not None})
    reviews = month_result_source_reviews(list(results))
    by_month = {month: [] for month in months}
    items = []
    for month, version, result_id in selected:
        item = _result_series_item(month, version, results.get(result_id), reviews.get(result_id, []))
        items.append(item)
        by_month[month].append(item)
    return {
        "start_month": start_month, "end_month": end_month, "items": items,
        "summary": _series_coverage(items, sum(matched_by_month.values())),
        "months": [{"period_month": month, **_series_coverage(by_month[month], matched_by_month[month])} for month in months],
        "departments": [{"id": key, "name": name} for key, name in sorted(departments.items(), key=lambda item: (item[1], item[0]))],
        "grades": sorted(grades),
    }


def compare_project_month_gsv(*, project_ids, period_month):
    """按选中顺序读取品牌及其同月确认来源，保留空值和不可比较的原因。"""
    if type(period_month) is not date or period_month.day != 1 or len(project_ids) < 2 or len(set(project_ids)) != len(project_ids):
        raise ValidationError("请选择同一业务月和至少两个不同品牌项目。")
    projects = Project.objects.filter(pk__in=project_ids).in_bulk()
    if len(projects) != len(project_ids):
        raise ValidationError("请重新选择存在的品牌项目。")
    versions = latest_project_rows(project_versions_in_month(period_month).filter(project_id__in=project_ids))
    scope = {"project_id__in": project_ids, "period_month": period_month, "status_code": ConfirmationStatus.CONFIRMED}
    metrics = latest_project_rows(MonthlyMetric.objects.filter(**scope))
    targets = latest_project_rows(MonthlyTarget.objects.filter(**scope))
    items = []
    last_day = _month_last_day(period_month)
    for project_id in project_ids:
        project = projects[project_id]
        version = versions.get(project_id)
        # 项目结束仍可查看有经营交集的历史月，跨入下月后按停业处理。
        active = version is not None and project.starts_on <= last_day and (project.ends_on is None or project.ends_on >= period_month)
        metric = metrics.get(project_id) if active else None
        target = targets.get(project_id) if active else None
        actual = metric.final_gsv if metric is not None else None
        goal = target.target_gsv if target is not None else None
        progress_issue = _progress_issue(active, actual, goal)
        items.append({
            "id": project_id, "project_name": version.project_name_snapshot if version else project.name,
            "project_code": project.project_code, "department_name": version.department_name_snapshot if active else None,
            "gsv": actual, "gsv_target": goal,
            "gsv_progress": gsv_completion_percent(actual, goal),
            "progress_issue": progress_issue,
            "metric_revision": metric.revision_no if metric is not None else None,
            "target_revision": target.revision_no if target is not None else None,
        })
    return items


def _progress_issue(active, actual, goal):
    if not active:
        return "OUTSIDE_PERIOD"
    if actual is None or goal is None:
        return "MISSING_CONFIRMED_VALUES"
    if goal <= 0:
        return "ZERO_TARGET"
    return None
