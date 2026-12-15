"""为项目月收入台账批量读取同月已确认的项目来源及版本。"""

from django.db.models import BooleanField, Case, Value, When
from apps.pm.models import ConfirmationStatus, MonthlyFinanceInput, MonthlyMetric, MonthlyTarget, ProjectPenaltyReport
from apps.pm.services.project_overview import latest_project_rows
from apps.pm.services.finance_inputs import original_month_inputs


def _amount(record, field):
    """保留模型的十进制精度；缺记录或确认版缺该字段均留空。"""
    value = getattr(record, field, None)
    return format(value, "f") if value is not None else None


def _source(record, source_type):
    """提供已采用的具体业务行，外部来源的记录、行号和版本独立保留。"""
    evidence = {"source_type": source_type, "source_id": record.pk, "revision_no": record.revision_no}
    if isinstance(record, (MonthlyMetric, MonthlyFinanceInput)):
        evidence.update(document_no=record.source_record_key, source_version=record.source_version_key,
                        source_line=record.source_line_key, source_reference=record.source_reference)
    return evidence


def get_project_sources(versions, month, *, detail=False):
    """按已授权的当月项目版本批量取数，结果按项目主键索引。

    调用方使用月末适用的 ProjectVersion 限定行范围，再按台账及原始来源权限投影。
    月报可能属于更早的项目部门，返回其部门以供逐行复核原资源范围。
    """
    versions = list(versions)
    filters = {"project_id__in": [version.project_id for version in versions],
               "period_month": month, "status_code": ConfirmationStatus.CONFIRMED}
    identity = ("id", "project_id", "revision_no")
    external = ("source_record_key", "source_version_key", "source_line_key", "source_reference") if detail else ()
    # 只取来源标记，避免月收入列表载入每份月度目标的逐日快照。
    targets = latest_project_rows(MonthlyTarget.objects.filter(**filters).annotate(
        calendar_budget=Case(When(original_budget_payload__has_key="calendar_rule", then=Value(True)),
                             default=Value(False), output_field=BooleanField()),
    ).only(*identity, "target_gsv", "target_settlement"))
    metrics = latest_project_rows(MonthlyMetric.objects.filter(**filters).select_related("project_version").only(
        *identity, "project_version__department_id", "final_gsv", *external))
    # 成本、预计回款日的工作台只复制已有扣罚值。凭据与版本须回到实际登记扣罚的原单。
    penalties = latest_project_rows(original_month_inputs(MonthlyFinanceInput.objects.filter(**filters), includes_cost_entry=False).only(
        *identity, "project_penalty", *external))
    reports = latest_project_rows(ProjectPenaltyReport.objects.filter(
        project_id__in=filters["project_id__in"], period_month=month).select_related("project_version").only(
            *identity, "project_penalty", "project_version__department_id", *(("source_reference",) if detail else ())))
    result = {}
    for version in versions:
        project_id = version.project_id
        target, metric, penalty = targets.get(project_id), metrics.get(project_id), penalties.get(project_id)
        report = reports.get(project_id)
        row = {
            "department_name": version.department_name_snapshot, "project_name": version.project_name_snapshot,
            "project_code": version.project.project_code, "planned_gsv": _amount(target, "target_gsv"),
            "planned_settlement": _amount(target, "target_settlement"), "actual_gsv": _amount(metric, "final_gsv"),
            "penalty_amount": _amount(report or penalty, "project_penalty"),
            "penalty_department_id": report.project_version.department_id if report else None,
            "calendar_budget": bool(target and target.calendar_budget),
            "metric_department_id": metric.project_version.department_id if metric else None,
        }
        if detail:
            sources = {"department_name": _source(version, "项目归属版本")}
            if target:
                sources["planned_gsv"] = sources["planned_settlement"] = _source(target, "项目月度目标")
            if metric:
                # 月报实播来源的更正影响 GMV 与时长，独立确认的 GSV 仍采用本版值。
                sources["actual_gsv"] = _source(metric, "项目月指标")
            if report:
                sources["penalty_amount"] = {**_source(report, "部门经理项目扣罚"), "source_reference": report.source_reference}
            elif penalty:
                sources["penalty_amount"] = _source(penalty, "项目月度财务输入")
            row["sources"] = sources
        result[project_id] = row
    return result
