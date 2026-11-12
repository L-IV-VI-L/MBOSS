"""提供经营看板及同一业务月品牌对比的已确认来源。"""

from calendar import monthrange
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from apps.pm.models import ConfirmationStatus, MonthlyMetric, MonthlyTarget, Project, ProjectVersion
from apps.pm.month_result_models import MonthResult
from apps.pm.services.month_results import month_result_review_payload, month_result_source_reviews
from kit.money import sum_money


SUMMARY_METRICS = {
    "gsv": None, "gsv_target": None, "income": "selected_income_amount", "total_cost": "total_cost", "profit": "profit_amount",
}


def latest_project_rows(query):
    """每个品牌按修订号取最新一行，确认状态由调用方指定。"""
    newest = query.filter(project_id=OuterRef("project_id")).order_by("-revision_no").values("pk")[:1]
    return {row.project_id: row for row in query.filter(pk=Subquery(newest)).order_by()}


def project_versions_in_month(period_month):
    """读取与北京时间业务月有交集的品牌属性版本。"""
    zone = timezone.get_default_timezone()
    start = datetime.combine(period_month, time.min, tzinfo=zone)
    end = datetime.combine(_month_last_day(period_month), time.max, tzinfo=zone)
    return ProjectVersion.objects.filter(effective_from_at__lte=end).filter(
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
        **review,
    }


def _metric_coverage(items, metric, review_field, is_capped):
    confirmed, missing_count, stale_count = [], 0, 0
    for item in items:
        amount = item[metric]
        if review_field is not None and review_field in item["source_review_fields"]:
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
