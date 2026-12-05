"""按人员成本已采用的工资原单核回各项目提成，只取实际进入本版应发的金额。"""
from collections import defaultdict
from decimal import Decimal

from django.db.models import Q
from django.db.models.functions import Coalesce
from apps.hr.payroll_models import PayrollLine
from .payroll import payroll_line_amount
from kit import money


def project_commission_lines(cost):
    """先定位有项目归属的普通工资提成，供工作台在解密金额前校验字段授权。"""
    wages = cost.lines.filter(cost_component_code="GROSS_WAGE").values("payroll_record_id")
    return PayrollLine.objects.filter(payroll_record_id__in=wages).filter(
        Q(performance_item__category_code="PROJECT_ROLE", performance_item__member__isnull=False,
          performance_item__performance_input__profit_basis_result__isnull=True)
        | Q(adjustment__revised_performance_item__category_code="PROJECT_ROLE",
            adjustment__revised_performance_item__member__isnull=False,
            adjustment__revised_performance_item__performance_input__profit_basis_result__isnull=True))


def project_commissions(cost):
    """项目提成就地计入项目，按财务成本月办理的利润提成有自己的原单。"""
    lines = project_commission_lines(cost).select_related("performance_item__member", "adjustment__revised_performance_item__member")
    amounts = defaultdict(lambda: Decimal("0.00"))
    references = []
    for line in lines.order_by("pk"):
        item = line.performance_item if line.performance_item_id else line.adjustment.revised_performance_item
        project = item.member.project_id
        amounts[project] = money.add(amounts[project], payroll_line_amount(line))
        references.append((line.pk, item.pk, project))
    return dict(amounts), references


def project_commission_references(cost):
    """只核对工资原单版本时直接读来源编号，列表无需解密员工提成。"""
    return list(project_commission_lines(cost).order_by('pk').values_list('pk',
        Coalesce('performance_item_id','adjustment__revised_performance_item_id'),
        Coalesce('performance_item__member__project_id','adjustment__revised_performance_item__member__project_id')))
