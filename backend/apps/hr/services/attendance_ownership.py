"""月出勤只在任用当月的完整在职区间可归属同一部门时授予部门范围。"""
from calendar import monthrange
from datetime import timedelta

from django.db.models import Q


def month_department(assignment_model, employment, month):
    """用历史任职覆盖在职日期，valid_to 不含当日，离职日仍属于任用。"""
    if employment is None:
        return None
    month_end = month.replace(day=monthrange(month.year, month.month)[1])
    spans = assignment_model.objects.filter(employment_id=employment.pk, status_code="CONFIRMED",
                                           valid_from__lte=month_end).filter(Q(valid_to__gt=month) | Q(valid_to__isnull=True))
    return covered_department(employment, month, month_end,
                              spans.order_by("valid_from").values_list("valid_from", "valid_to", "department_id"))


def covered_department(employment, month, month_end, spans):
    """单行登记与批量候选均按相同覆盖范围计算，传入按生效日排序的历史段。"""
    start = max(month, employment.hired_on)
    last = min(month_end, employment.left_on or month_end)
    if start > last:
        return None
    department = None
    covered_through = start.toordinal() - 1
    for begin, end, dept in spans:
        if begin > last or (end is not None and end <= start):
            continue
        if not dept or department not in (None, dept) or begin.toordinal() > covered_through + 1:
            return None
        department = dept
        covered_through = max(covered_through, (min(last, end - timedelta(days=1)) if end else last).toordinal())
    return department if covered_through >= last.toordinal() else None
