"""成本分析看板及原单钻取，两种读取共用同一期间、冻结版本和授权。"""

from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .analytics_workbench import period
from .models import CompanyOperatingReport
from .services.company_reports import REPORT_ITEMS
from .services.cost_analysis import BUCKETS, CostAccess, summarize
from .services.project_labor import REPORT


def identifier(value):
    if (
        not value
        or not value.isascii()
        or not value.isdecimal()
        or len(value) > 19
        or not 0 < int(value) < 2**63
    ):
        raise ValidationError("请核对部门、项目或月报版次。")
    return int(value)


def chosen_reports(months, query):
    """按月只查询选中版本。旧汇总钻取时，0 表示该月在查询时尚未出表。"""
    labels = {m.strftime("%Y-%m"): m for m in months}
    chosen = {}
    if "versions" in query:
        pairs = [t.split(":") for t in query["versions"].split(",")]
        if len(pairs) != len(months) or any(len(p) != 2 or p[0] not in labels for p in pairs):
            raise ValidationError("月报版本和查询期间不符，请重新查询。")
        chosen = {labels[tag]: 0 if n == "0" else identifier(n) for tag, n in pairs}
        if len(chosen) != len(months):
            raise ValidationError("月份版本重复，请重新查询。")
    if "revision" in query:
        if "month" not in query or "versions" in query:
            raise ValidationError("请为指定版本选择一个月份。")
        chosen[labels[query["month"]]] = identifier(query["revision"])
    if "month" in query:
        months = [labels[query["month"]]]
    # 对历史版本很多的月份也只读取必需的快照。
    from django.db.models import Max, Q

    indexes = dict(
        CompanyOperatingReport.objects.filter(period_month__in=months)
        .values_list("period_month")
        .annotate(latest=Max("revision_no"))
        .order_by()
    )
    targets = {month: chosen.get(month, indexes.get(month)) for month in months}
    where = Q(pk__in=[])
    for month, revision in targets.items():
        if revision:
            where |= Q(period_month=month, revision_no=revision)
    records = {row.period_month: row for row in CompanyOperatingReport.objects.filter(where)}
    if any(revision and month not in records for month, revision in targets.items()):
        raise ValidationError("未找到所选月份的月报版本。")
    return months, records


class CostAnalysis(ResourceAPIView):
    """跨项目和公司范围的分项成本查询，只读已出表月份。"""

    resource_code = REPORT
    action_map = {"get": "view"}
    sources = False

    @projected_list
    def get(self, request):
        common = ("start_month", "end_month", "department_id", "project_name", "page", "page_size")
        params = common + (
            ("project_id", "bucket", "item", "month", "revision", "versions") if self.sources else ()
        )
        validate_query(request, params)
        query = request.query_params
        months = period(request)
        if "month" in query and query["month"] not in {m.strftime("%Y-%m") for m in months}:
            raise ValidationError("来源月份超出所选期间。")
        name = query.get("project_name", "").strip()
        if "project_name" in query and not 1 <= len(name) <= 128:
            raise ValidationError("项目名称应为 1 至 128 个字符。")
        department = identifier(query["department_id"]) if "department_id" in query else None
        access = CostAccess(self.policy, department, name)
        pager = APIPagination()
        pager.allowed_query_params = params
        months, records = chosen_reports(months, query)
        data, lines = summarize(months, records, access)
        if self.sources:
            bucket = query.get("bucket")
            item = query.get("item")
            if ("bucket" in query and bucket not in BUCKETS) or (
                "item" in query and item not in (*REPORT_ITEMS, "UNMAPPED")
            ):
                raise ValidationError("请选择有效的成本类别或科目。")
            if bucket in ("company", "pending") and not access.company:
                raise PolicyDenied("scope")
            if "project_id" in query:
                project = identifier(query["project_id"])
                if not any(row["project_id"] == project for row in data["results"]):
                    raise PolicyDenied("scope")
                lines = [row for row in lines if row["project_id"] == project]
            rows = [
                r
                for r in lines
                if (not bucket or r["bucket"] == bucket)
                and (not item or (r["item"] == item and (bucket == "pending" or r["bucket"] != "pending")))
            ]
            rows.sort(
                key=lambda r: (r["month"], r["project_id"] or 0, r["source_kind"], r["source_id"], r["item"]),
                reverse=True,
            )
            payload = {}
        else:
            rows = data.pop("results")
            payload = {
                **data,
                "start_month": months[0].strftime("%Y-%m"),
                "end_month": months[-1].strftime("%Y-%m"),
            }
        payload["results"] = list(pager.paginate_queryset(rows, request))
        payload["count"] = pager.page.paginator.count
        record_read(
            actor=request.user,
            resource=REPORT,
            action="cost_analysis_sources" if self.sources else "cost_analysis",
        )
        return Response(payload, headers={"Cache-Control": "private, no-store"})
