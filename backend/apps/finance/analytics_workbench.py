"""收入开票与回款分析的只读入口，沿用项目月度对账和每类财务原单的读取授权。"""

from datetime import date
from functools import lru_cache

from django.core.exceptions import ValidationError
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.pm.models import Project
from apps.pm.workbench_params import MAX_RANGE_MONTHS, report_month
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .services.analytics import Analysis, CASH_METRICS, INCOME_METRICS, OVERVIEW_METRICS, income_invoice
from .services.collection_analytics import collection_report, receipt_flows
from .services.reconciliation import last_day


REPORT = "finance.reconciliation"
INCOME_FIELDS = {
    REPORT: ("id", "project_name", "period_month", "month_income", "month_invoiced"),
    "finance.income": (
        "id",
        "project_id",
        "settled_at",
        "settlement_no",
        "settlement_amount",
        "status_code",
    ),
    "finance.invoice": (
        "id",
        "project_id",
        "invoice_no",
        "issued_on",
        "gross_amount",
        "cancellation_on",
        "exception_kind",
        "status_code",
    ),
}
CASH_FIELDS = {
    REPORT: (
        "id",
        "project_name",
        "period_month",
        "month_cash",
        "month_applied",
        "closing_balance",
    ),
    "finance.receipt": (
        "id",
        "project_id",
        "financial_record_key",
        "occurred_at",
        "collection_amount",
        "status_code",
    ),
    "finance.receivable": (
        "id",
        "project_id",
        "receivable_no",
        "balance",
        "movements",
        "kind",
        "amount",
        "effective_on",
        "receipt_id",
        "recognized_on",
        "status_code",
    ),
}


OVERVIEW_FIELDS = {
    **INCOME_FIELDS,
    REPORT: (*INCOME_FIELDS[REPORT], "month_cash"),
    "finance.receipt": CASH_FIELDS["finance.receipt"],
}


def period(request):
    """读取两个自然月边界；年月格式与项目工作台一致。"""
    start = report_month(request, "start_month")
    end = (
        report_month(request, "end_month")
        if "end_month" in request.query_params
        else start
    )
    first = start.year * 12 + start.month - 1
    last = end.year * 12 + end.month - 1
    if start.year < 1000 or end.year > 9998 or not 0 <= last - first < MAX_RANGE_MONTHS:
        raise ValidationError("请选择顺序正确且不超过 24 个月的期间。")
    return [date(i // 12, i % 12 + 1, 1) for i in range(first, last + 1)]


def cutoff(value, default):
    if value is None:
        return default
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value or not 1000 <= result.year <= 9998:
            raise ValueError
        return result
    except ValueError as error:
        raise ValidationError("请输入有效的截至日期。") from error


def visible_projects(policy, query, pk, fields):
    """列表及原单使用同一项目范围。只有具备项目部门读取权时才返回部门候选。"""
    scope = policy.scope(REPORT, "view")
    projects = (
        scope.filter(Project.objects.all()).select_related("department").order_by("pk")
    )
    # 对账动作和各原单动作的项目部门取交集。例如一个账号能查全公司对账、
    # 但只能查甲部门发票，收入票据看板就应在甲部门内正常办理。
    for resource in fields:
        if resource != REPORT:
            allowed = policy.departments_with_access(resource, "view")
            projects = projects.filter(department_id__in=allowed.values("pk"))
    try:
        policy.require_query_fields("pm.project", "view", ("department_id",))
        departments = policy.departments_with_access(
            "pm.project", "view", plain_fields=("department_id",)
        )
        departments = dict(
            departments.filter(
                pk__in=projects.order_by().values("department_id")
            ).values_list("pk", "name")
        )
    except PolicyDenied:
        departments = {}
    department_id = query.get("department_id")
    if department_id is not None:
        if (
            not department_id.isascii()
            or not department_id.isdecimal()
            or len(department_id) > 19
        ):
            raise ValidationError("请选择有效部门。")
        department_id = positive_id(int(department_id))
        if department_id not in departments:
            raise PolicyDenied("scope")
        projects = projects.filter(department_id=department_id)
    if "project_name" in query:
        name = query["project_name"].strip()
        if not 1 <= len(name) <= 128:
            raise ValidationError("项目名称应为 1 至 128 个字符。")
        policy.require_query_fields(REPORT, "view", ("project_name",))
        projects = projects.filter(name__icontains=name)
    return (
        [scope.get(projects, pk)] if pk is not None else list(projects)
    ), departments


class FinanceAnalysis(ResourceAPIView):
    resource_code = REPORT
    action_map = {"get": "view"}
    kind = "income-invoice"
    reports = {
        "income-invoice": (INCOME_FIELDS, INCOME_METRICS),
        "collections": (CASH_FIELDS, CASH_METRICS),
        "overview": (OVERVIEW_FIELDS, OVERVIEW_METRICS),
    }

    def get(self, request, pk=None):
        params = (
            "start_month",
            "end_month",
            "project_name",
            "department_id",
            "page",
            "page_size",
        )
        if self.kind == "collections":
            params += ("as_of",)
        if pk is not None:
            params += ("source_metric",)
        validate_query(request, params)
        months = period(request)
        as_of = cutoff(request.query_params.get("as_of"), last_day(months[-1]))
        fields, metrics = self.reports[self.kind]
        source_metric = request.query_params.get("source_metric")
        if source_metric is not None and (
            source_metric not in metrics or source_metric not in ("income", "invoiced", "cash", "balance")
        ):
            raise ValidationError("请选择此看板支持的原单口径。")
        with report_snapshot():
            projects, departments = visible_projects(
                self.policy, request.query_params, pk, fields
            )

            @lru_cache(maxsize=None)
            def authorize(resource, department):
                if department is None:
                    return
                states = self.policy.read_fields(
                    resource, "view", Ownership(department_id=department)
                )
                if any(states.get(field) != "PLAIN" for field in fields[resource]):
                    raise PolicyDenied("field")

            # 禁止金额不可见的旧部门或部分来源以零并入合计。各部门内同时满足
            # 报表及原单字段条件。没有项目也须先核对来源动作，以免空结果绕过授权。
            for resource in fields:
                self.policy.require_action(resource, "view")
            for department in {p.department_id for p in projects}:
                for resource in fields:
                    authorize(resource, department)
            report = Analysis(
                projects,
                months,
                as_of,
                metrics,
                pk is not None,
                source_metric=source_metric,
            )
            if self.kind == "collections":
                collection_report(report, authorize)
            else:
                income_invoice(report, authorize)
                if self.kind == "overview":
                    # 在同一项目交集和事务快照内读收款，退款独立列示。
                    receipt_flows(report, authorize, until=report.end)
            totals, trend, by_project = report.result()
            pager = APIPagination()
            pager.allowed_query_params = params
            values = {
                "start_month": months[0].strftime("%Y-%m"),
                "end_month": months[-1].strftime("%Y-%m"),
                "as_of": as_of.isoformat(),
            }
            if pk is None:
                page = pager.paginate_queryset(projects, request)
                values.update(
                    totals=totals,
                    trend=trend,
                    departments=[
                        {"id": key, "name": name}
                        for key, name in sorted(
                            departments.items(), key=lambda p: (p[1], p[0])
                        )
                    ],
                    results=[
                        {
                            "project_id": p.pk,
                            "project_name": p.name,
                            "department_id": p.department_id
                            if p.department_id in departments
                            else None,
                            **by_project[p.pk],
                        }
                        for p in page
                    ],
                )
            else:
                report.sources.sort(
                    key=lambda r: (r["on"], r["source_id"], r["kind"]), reverse=True
                )
                page = pager.paginate_queryset(report.sources, request)
                values.update(
                    # 单项目汇总和原单使用同一来源快照、金额读权及自然月。
                    project_id=pk, project_name=projects[0].name, totals=by_project[pk], results=page
                )
            values["count"] = pager.page.paginator.count
            record_read(actor=request.user, resource=REPORT, action="view", target=pk)
        return Response(values, headers={"Cache-Control": "private, no-store"})
