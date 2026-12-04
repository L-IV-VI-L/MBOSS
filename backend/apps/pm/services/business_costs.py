"""财务按项目月登记基础成本和支出比例，冻结计算所采用的项目月 GSV 版本。"""
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from kit import money

from apps.pm.models import MonthlyMetric
from .finance_inputs import confirm_monthly_finance_input, record_monthly_finance_input
from .income_plan import check_version, month_inputs
from .operations import _decimal, _project_lock, _required_text


def current_metric(project_id, month):
    """项目 GSV 取品牌已确认的项目月指标。"""
    return MonthlyMetric.objects.filter(project_id=project_id, period_month=month,
                                        status_code="CONFIRMED").order_by("-revision_no").first()


def cost_parts(record, metric):
    """只在比例需要 GSV 时等待确认指标。旧版只填基础成本的原单保留其已登记金额。"""
    rate = record.expense_rate
    gsv = metric.final_gsv if metric else None
    variable = total = None
    if rate is not None:
        if rate < 0:
            raise ValidationError("月度支出比例为负，请核对费用原单。")
        if rate == 0 or gsv is not None:
            with localcontext() as ctx:
                ctx.prec = 50
                variable = money.round_money(money.mul(gsv or 0, rate))
                DecimalValidator(18, 2)(variable)
    if record.base_cost is not None and (rate is None or variable is not None):
        total = money.add(record.base_cost, variable or 0)
        DecimalValidator(18, 2)(total)
    return variable, total


@transaction.atomic
def register_cost(project, month, version, base, percent, reference, actor):
    """锁内保留该月其他财务事实，遇并行更正时要求经办人重读。"""
    project = _project_lock(project.pk)
    latest, current = month_inputs(project, month)
    base = _decimal(base, "base_cost", 18, 2)
    percent = _decimal(percent, "expense_percent", 12, 6)
    if base is None or percent is None or base < 0 or percent < 0:
        raise ValidationError("基础成本和支出比例均须填零或正数。")
    rate = percent / Decimal(100)
    reason = _required_text(reference, "cost_reference", 255)
    key = f"BUSINESS-COST-{project.pk}-{month:%Y%m}"
    if (type(version) is int and latest and latest == current and version in (latest.revision_no - 1, latest.revision_no)
        and latest.source_record_key == key and latest.base_cost == base and latest.expense_rate == rate
        and latest.source_reference == reason):
        return latest
    check_version(latest, version)
    if latest and latest.status_code not in ("CONFIRMED", "VOID"):
        raise ValidationError("该月有一版财务来源待处理，请先完成核对。")
    preserved = {field: getattr(current, field) for field in (
        "expected_collection_on", "project_penalty", "sales_expense", "input_note")} if current else {}
    row = record_monthly_finance_input(project_id=project.pk, period_month=month, base_cost=base, expense_rate=rate,
        source_system_code="WORKBENCH", source_record_key=key, source_version_key=str(version + 1),
        source_line_key="BUSINESS_COST", source_reference=reason, supersedes_id=latest.pk if latest else None,
        correction_reason=reason if latest else None, actor_id=actor, **preserved)
    return confirm_monthly_finance_input(row.pk, actor_id=actor)
