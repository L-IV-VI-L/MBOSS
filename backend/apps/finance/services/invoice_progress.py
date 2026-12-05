"""按结算原单核对有效票面。结算业务月、实际开票日期和实际结款月各自保留。"""
from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models import Count, Exists, OuterRef, Window

from apps.finance.invoice_models import Invoice
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import with_current_settlement_feedback
from kit import money


INVOICE_FIELDS = ("project_id", "business_period_month", "status_code", "exception_origin_id",
                  "exception_kind", "settlement_feedback_id", "gross_amount")
SETTLEMENT_FIELDS = ("project_id", "business_period_month", "status_code", "settlement_no", "settlement_amount")


@dataclass
class SettlementInvoices:
    settlement: object
    entries: list = field(default_factory=list)

    @property
    def net(self):
        return money.sum_money(amount for _, amount in self.entries)

    @property
    def remaining(self):
        target = self.settlement.settlement_amount
        if self.settlement.number_count > 1 or target is None or target < 0:
            return None
        return max(money.ZERO, money.sub(target, self.net))

    @property
    def status(self):
        target, net = self.settlement.settlement_amount, self.net
        if self.remaining is None or net < 0 or net > target:
            return "待核对"
        if target == 0:
            return "无需开票"
        if net == 0:
            return "全冲待重开" if any(row.exception_kind == "CREDIT" for row, _ in self.entries) else "待开票"
        if net < target:
            return "部分开票"
        return "补开完成" if (sum(1 for row, _ in self.entries if not row.exception_kind) > 1
                            or any(row.exception_kind == "REISSUE" for row, _ in self.entries)) else "已开齐"


@dataclass
class ProjectInvoices:
    settlements: dict = field(default_factory=dict)
    independent: list = field(default_factory=list)
    source_departments: set = field(default_factory=set)
    unresolved: bool = False

    def values(self):
        lines = list(self.settlements.values())
        states = {line.status for line in lines}
        net = money.sum_money(line.net for line in lines)
        remaining = [line.remaining for line in lines]
        if self.unresolved or "待核对" in states:
            status = "待核对"
        elif not lines:
            status = "仅独立开票" if self.independent else "无已确认结算"
        elif states == {"无需开票"}:
            status = "无需开票"
        elif not any(remaining):
            status = "补开完成" if "补开完成" in states else "已开齐"
        elif net > 0:
            status = "部分开票"
        else:
            status = "全冲待重开" if "全冲待重开" in states else "待开票"
        return {"invoice_status": status,
                "effective_invoice_amount": None if self.unresolved else money.fmt(net),
                "remaining_invoice_amount": (money.fmt(money.sum_money(remaining))
                                             if lines and None not in remaining and not self.unresolved else None),
                "independent_invoice_amount": money.fmt(money.sum_money(amount for _, amount in self.independent))}


def invoice_progress(project_ids, month):
    """只采用每张票的最新确认版。冲红、重开、换开按关联链回到同一笔结算。"""
    result = defaultdict(ProjectInvoices)
    sources = with_current_settlement_feedback(SettlementFeedback.objects.filter(
        project_id__in=project_ids, feedback_kind_code="SETTLEMENT")).filter(business_period_month=month)
    for source in sources.annotate(number_count=Window(Count("pk"), partition_by=["project_id", "financial_record_key"])):
        project = result[source.project_id]
        project.settlements[source.feedback_key] = SettlementInvoices(source)
        project.source_departments.add(source.confirmed_department_id)

    newer = Invoice.objects.filter(invoice_key=OuterRef("invoice_key"), status_code="CONFIRMED",
                                   revision_no__gt=OuterRef("revision_no"))
    rows = Invoice.objects.filter(~Exists(newer), project_id__in=project_ids, status_code="CONFIRMED").select_related(
        "exception_origin", "settlement_feedback").order_by("issued_on", "pk")
    by_key = {row.invoice_key: row for row in rows}
    roots = {}
    for item in by_key.values():
        row, path = item, []
        while row and row.invoice_key not in roots and row.exception_origin_id:
            path.append(row.invoice_key)
            parent_key = row.exception_origin.invoice_key
            row = by_key.get(parent_key) if parent_key not in path else None
        root = roots.get(row.invoice_key, row) if row else None
        roots.update(dict.fromkeys(path, root))
        if root is None or root.project_id != item.project_id:
            if item.business_period_month == month:
                result[item.project_id].unresolved = True
            continue
        project = result[item.project_id]
        delta = item.gross_amount
        if item.exception_kind == "CREDIT":
            delta = money.sub(0, delta)
        elif item.exception_kind == "REPLACE":
            # 原票全额作废和新票同一笔办理，净变动只取两张票面差。
            delta = money.sub(delta, item.exception_origin.gross_amount)
        adopted = root.settlement_feedback
        if adopted is None:
            if root.business_period_month == month:
                project.independent.append((item, delta))
        elif adopted.feedback_key in project.settlements:
            project.source_departments.add(adopted.confirmed_department_id)
            project.settlements[adopted.feedback_key].entries.append((item, delta))
    return result
