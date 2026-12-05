"""利润提成从确认绩效归入项目成本。发薪、成本分摊和月结都引用同一笔绩效。"""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.finance.models import CommissionCostAssignment
from apps.hr.employee_cost_models import EmployeeMonthCostLine
from apps.hr.payroll_models import PaymentFeedback, PayrollLine
from apps.hr.performance_result_models import PerformanceItem
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.pm.models import Project
from kit import money


def month_date(value):
    """只接收完整年月，月份选择器与 API 共用精确校验。"""
    try:
        month = date.fromisoformat(value + "-01")
        if len(value) != 7 or month.isoformat()[:7] != value or month.year < 1000 or value == "9999-12":
            raise ValueError
        return month
    except (TypeError, ValueError):
        raise ValidationError({"cost_month": "请选择有效的成本归属月，格式为 YYYY-MM。"}) from None


def candidates():
    """更新的已确认绩效替换同一经济事项，未确认的草稿不会抢占原单。"""
    newer = PerformanceItem.objects.filter(item_key=OuterRef("item_key"), status_code="CONFIRMED",
                                          revision_no__gt=OuterRef("revision_no"))
    return PerformanceItem.objects.filter(
        status_code="CONFIRMED", category_code="PROJECT_ROLE", performance_input__profit_basis_result__isnull=False,
        member__isnull=False, confirmed_at__isnull=False,
    ).exclude(Exists(newer)).select_related("member__project", "performance_input__profit_basis_result")


def latest_payment(item):
    """只认当前有效的实际付款。补发可通过工资更正行回查。"""
    newer = PaymentFeedback.objects.filter(payroll_record_id=OuterRef("payroll_record_id"),
        status_code="CONFIRMED", revision_no__gt=OuterRef("revision_no"))
    records = PayrollLine.objects.filter(Q(performance_item=item) | Q(adjustment__revised_performance_item=item))
    return PaymentFeedback.objects.filter(payroll_record_id__in=records.values("payroll_record_id"),
        status_code="CONFIRMED", payment_status_code=PaymentFeedback.Result.PAID).exclude(
        Exists(newer)).order_by("-occurred_at", "-pk").first()


@transaction.atomic
def assign(item, month, expected_revision, reason, actor_id):
    """与项目月结共用项目锁。旧请求只可重复本次结果，不能覆盖其他财务的后续更正。"""
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValidationError("请刷新后核对当前成本归属版本。")
    if not isinstance(reason, str) or len(reason.strip()) > 500:
        raise ValidationError("更正原因最多 500 字。")
    reason = reason.strip()
    Project.objects.select_for_update().get(pk=item.member.project_id)
    if not candidates().filter(pk=item.pk).exists():
        raise ValidationError("绩效原单已变化，请刷新后核对。")
    previous = CommissionCostAssignment.objects.filter(item_key=item.item_key).order_by("-revision").first()
    revision = previous.revision if previous else 0
    if previous and previous.item_id == item.pk and previous.cost_month == month:
        if expected_revision == revision or (expected_revision == revision - 1 and reason == previous.reason):
            return previous
    if expected_revision != revision:
        raise ValidationError("另一位经办人已更新成本归属，请刷新后再确认。")
    if previous and not reason:
        raise ValidationError({"reason": "更正已登记的成本归属时请填写原因。"})
    return CommissionCostAssignment.objects.create(item=item, item_key=item.item_key, revision=revision + 1,
        supersedes=previous, project_id=item.member.project_id, performance_month=item.period_month,
        confirmation_month=timezone.localdate(item.confirmed_at).replace(day=1), payment=latest_payment(item),
        cost_month=month, reason=reason, created_by_id=actor_id, updated_by_id=actor_id)


def postings(project_id, month):
    """先按经济事项取生效原单再取月份，改归属后原月份不会留下旧成本。"""
    return CommissionCostAssignment.objects.filter(project_id=project_id, cost_month=month,
        successor__isnull=True).select_related("item").order_by("pk")


def snapshot(project_id, month):
    """月结只冻结项目合计、凭据编号和本业绩月的可加回额，个人金额仍在绩效密文中。"""
    rows = list(postings(project_id, month))
    if not rows:
        return None
    total = own = Decimal("0.00")
    for row in rows:
        amount = get_performance_item_amounts(row.item).net_amount
        if amount is None:
            raise ValidationError("已选成本归属的绩效原单缺少确认金额。")
        total = money.add(total, amount)
        if row.performance_month == month:
            own = money.add(own, amount)
    return {"assignment_ids": [row.pk for row in rows], "total": money.fmt(total),
            "same_performance_month": money.fmt(own)}


def embedded_in_payroll(cost):
    """按人员成本实际采用的工资明细剔除已单列的利润提成，包括补发差额。"""
    from apps.hr.services.payroll import payroll_line_amount
    originals = EmployeeMonthCostLine.objects.filter(employee_month_cost=cost, cost_component_code="GROSS_WAGE")
    lines = PayrollLine.objects.filter(payroll_record_id__in=originals.values("payroll_record_id")).filter(
        Q(performance_item__performance_input__profit_basis_result__isnull=False)
        | Q(adjustment__revised_performance_item__performance_input__profit_basis_result__isnull=False))
    return sum((money.d(payroll_line_amount(line)) for line in lines), Decimal("0.00"))
