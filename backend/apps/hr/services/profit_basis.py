"""利润提成以已确认项目月结的计提前利润为依据，项目成本归属后可继续回查同一基数。"""
from django.db.models import F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from apps.pm.month_result_models import MonthResult


CODE = "project_net_profit"


def value(result):
    """未单列过利润提成的旧结款月结可沿用原确认利润。"""
    return result.precommission_profit if result.precommission_profit is not None else result.profit_amount


def confirmed(project_id, month):
    """保留仅由本笔提成入账引起的等价月结基数，防止重复计提。"""
    from apps.finance.services.commission_costs import snapshot
    from apps.pm.services.month_results import VERSION, get_confirmed_month_result, month_result_source_reviews
    from kit import money
    row = get_confirmed_month_result(project_id=project_id, period_month=month)
    if not row or row.calculation_version != VERSION or value(row) is None:
        return None
    for issue in month_result_source_reviews([row.pk]).get(row.pk, ()):
        if issue["code"] != "COMMISSION_MONTH_CHANGED":
            return None
        old = row.calculation_snapshot.get("profit_commissions") or {}
        current = snapshot(project_id, month) or {}
        # 其他业绩月的提成归入本月会改变利润，须待财务重新月结。
        if money.sub(old.get("total", 0), old.get("same_performance_month", 0)) != money.sub(
            current.get("total", 0), current.get("same_performance_month", 0)):
            return None
    versions = MonthResult.objects.filter(project_id=project_id, period_month=month, status_code="CONFIRMED",
        revision_no__lt=row.revision_no).order_by("-revision_no")
    for previous in versions:
        if previous.calculation_version != row.calculation_version or value(previous) != value(row):
            break
        row = previous
    return row


def stale():
    """核算和工资采用前识别已确认月结对计提基数的实质更正。"""
    return Q(profit_basis_result__isnull=False) & (
        ~Q(profit_basis_result__status_code="CONFIRMED") | Q(_current_profit_basis__isnull=True)
        | ~Q(_current_profit_basis=F("_original_profit_basis")))


def with_current_basis(query):
    """单次查询比较新旧版本的计提前金额。"""
    current = MonthResult.objects.filter(project_id=OuterRef("profit_basis_result__project_id"),
        period_month=OuterRef("profit_basis_result__period_month"), status_code="CONFIRMED").annotate(
        basis=Coalesce("precommission_profit", "profit_amount")).order_by("-revision_no").values("basis")[:1]
    return query.alias(_current_profit_basis=Subquery(current),
        _original_profit_basis=Coalesce("profit_basis_result__precommission_profit", "profit_basis_result__profit_amount"))
