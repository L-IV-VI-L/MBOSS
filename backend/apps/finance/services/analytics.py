"""项目看板将按发生日的流量与单个截至日的存量分别汇总，页码不改变统计范围。"""

from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.db.models import Case, Count, Exists, F, OuterRef, Q, Value, When, Window
from django.utils.timezone import localdate

from apps.finance.invoice_models import Invoice
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.services.finance_inputs import (
    settlement_month_bounds,
    with_current_settlement_feedback,
)
from kit import money
from .reconciliation import last_day


ZONE = ZoneInfo("Asia/Shanghai")
INCOME_METRICS = ("income", "invoiced", "difference")
OVERVIEW_METRICS = ("income", "invoiced", "cash", "refunds")
CASH_METRICS = ("cash", "refunds", "net_cash", "applied", "unapplied", "balance")


def add_amount(first, second):
    """缺少原单金额或来源冲突必须一路保留到总体。"""
    return None if first is None or second is None else money.add(first, second)


def display(amount):
    return None if amount is None else money.fmt(amount)


class Analysis:
    """项目、月份、总体均来自同一批明细。未选原单时不保留明细行。"""

    def __init__(self, projects, months, as_of, metrics, detail, source_metric=None):
        self.projects = projects
        self.months = months
        self.start = months[0]
        self.end = last_day(months[-1])
        self.as_of = as_of
        self.metrics = metrics
        self.detail = detail
        self.source_metric = source_metric
        self.sources = []
        self.by_project = {p.pk: dict.fromkeys(metrics, money.ZERO) for p in projects}
        self.by_month = {month: dict.fromkeys(metrics, money.ZERO) for month in months}

    def flow(self, project_id, day, metric, amount):
        if self.start <= day <= self.end:
            month = self.by_month[day.replace(day=1)]
            project = self.by_project[project_id]
            month[metric] = add_amount(month[metric], amount)
            project[metric] = add_amount(project[metric], amount)

    def stock(self, project_id, day, metric, amount):
        # 月趋势始终取该月末。独立指定的截至日只影响 KPI 和项目行。
        if day == self.as_of:
            row = self.by_project[project_id]
            row[metric] = add_amount(row[metric], amount)
        month = day.replace(day=1)
        if month in self.by_month and day == last_day(month):
            row = self.by_month[month]
            row[metric] = add_amount(row[metric], amount)

    def source(self, metric, kind, label, on, amount, resource, source_id):
        if not self.detail:
            return
        # 余额按截至日汇总；同期间内已生效的核销和冲回列为核对依据。
        supports_balance = self.source_metric == "balance" and metric == "applied" and on <= self.as_of
        if self.source_metric and self.source_metric != metric and not supports_balance:
            return
        self.sources.append(
            dict(
                kind=kind,
                label=label,
                on=on.isoformat(),
                amount=display(amount),
                source_id=source_id,
                source_resource=resource,
            )
        )

    def result(self):
        """差额采用各自期间原单。总计及趋势不把任何缺失项目折为零。"""
        all_projects = self.by_project.values()
        total = dict.fromkeys(self.metrics, money.ZERO)
        for project in all_projects:
            for key in self.metrics:
                total[key] = add_amount(total[key], project[key])
        for row in [*all_projects, *self.by_month.values(), total]:
            if "difference" in row:
                row["difference"] = (
                    money.sub(row["income"], row["invoiced"])
                    if row["income"] is not None and row["invoiced"] is not None
                    else None
                )
            if "net_cash" in row:
                row["net_cash"] = (
                    money.sub(row["cash"], row["refunds"])
                    if row["cash"] is not None and row["refunds"] is not None
                    else None
                )

        def formatted(row):
            return {k: display(v) for k, v in row.items()}

        return (
            formatted(total),
            [
                {**formatted(row), "period_month": month.strftime("%Y-%m")}
                for month, row in self.by_month.items()
            ],
            {pk: formatted(row) for pk, row in self.by_project.items()},
        )


def income_invoice(report, verify_department):
    """经营收入按实际结款日，开票按实际开票/作废日。结算业务月只用于原单追溯。"""
    start = datetime.combine(report.start, time.min, ZONE)
    end = datetime.combine(report.end, time.max, ZONE)
    current = with_current_settlement_feedback(
        SettlementFeedback.objects.filter(
            project_id__in=report.by_project,
            feedback_kind_code="SETTLEMENT",
            occurred_at__range=(start, end),
        )
    )
    # 使用数据库自身的单号排序规则；同一月同项目出现两条当前链时提示待核。
    # 用带时区的月份边界比较原值，兼容没有命名时区表的 Windows MySQL。
    month_number = Case(
        *(
            When(occurred_at__range=settlement_month_bounds(month), then=Value(i))
            for i, month in enumerate(report.months)
        )
    )
    current = current.annotate(
        number_count=Window(
            expression=Count("pk"),
            partition_by=[F("project_id"), month_number, F("financial_record_key")],
        )
    )
    for item in current.iterator():
        verify_department("finance.income", item.confirmed_department_id)
        day = localdate(item.occurred_at, ZONE)
        value = item.settlement_amount if item.number_count == 1 else None
        report.flow(item.project_id, day, "income", value)
        report.source(
            "income", "最终结款", item.financial_record_key, day, value, "finance.income", item.pk
        )

    newer = Invoice.objects.filter(
        invoice_key=OuterRef("invoice_key"),
        status_code="CONFIRMED",
        revision_no__gt=OuterRef("revision_no"),
    )
    invoices = (
        Invoice.objects.filter(
            ~Exists(newer), project_id__in=report.by_project, status_code="CONFIRMED"
        )
        .filter(
            Q(issued_on__range=(report.start, report.end))
            | Q(cancellation_on__range=(report.start, report.end))
        )
        .select_related(
            "cancellation_feedback",
            "feedback",
            "settlement_feedback",
            "exception_origin__feedback",
        )
    )
    labels = {"CREDIT": "红冲", "REISSUE": "重开", "REPLACE": "换开"}
    for item in invoices.iterator():
        for source in (
            item.feedback,
            item.cancellation_feedback,
            item.settlement_feedback,
            item.exception_origin.feedback if item.exception_origin_id else None,
        ):
            if source is not None:
                verify_department("finance.invoice", source.confirmed_department_id)
        if item.issued_on and report.start <= item.issued_on <= report.end:
            value = (
                -item.gross_amount
                if item.exception_kind == "CREDIT"
                else item.gross_amount
            )
            report.flow(item.project_id, item.issued_on, "invoiced", value)
            report.source(
                "invoiced", labels.get(item.exception_kind, "开票"),
                item.invoice_no,
                item.issued_on,
                value,
                "finance.invoice",
                item.pk,
            )
        if (
            item.exception_kind == "REPLACE"
            and item.cancellation_on
            and report.start <= item.cancellation_on <= report.end
        ):
            evidence = item.cancellation_feedback
            value = (
                evidence.invoice_amount
                if evidence and evidence.status_code == "CONFIRMED"
                else None
            )
            report.flow(item.project_id, item.cancellation_on, "invoiced", value)
            report.source(
                "invoiced", "作废冲减",
                item.invoice_no,
                item.cancellation_on,
                value,
                "finance.invoice",
                item.pk,
            )
