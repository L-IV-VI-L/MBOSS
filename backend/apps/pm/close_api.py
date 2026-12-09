"""按历史项目部门核对项目月结，生成时锁定项目并复读用户已核准的来源。"""
from datetime import date
from django.core.exceptions import ValidationError
from django.urls import path
from django.utils import timezone
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import BusinessListView, related
from apps.rbac.api.row_commands import RowCommand, command_projection
from apps.rbac.services.policy import PolicyDenied
from apps.hr.adopted_documents import doc, project_source
from apps.rbac.services.declarations import Ownership
from .close_declaration import CLOSE_OPTIONAL, CLOSE_REQUIRED, COST_ENTRY
from .declaration import RESULT_MONEY
from .models import ProjectVersion
from .project_sales_api import month_access as project_sales_month_access
from .close_source_detail import expense_target, urlpatterns as source_detail_urls
from .labor_api import LaborShares
from .services.close_review import COMPONENTS, ClosingSources, month_versions
from .services.business_costs import cost_parts, current_metric, register_cost
from .services.income_plan import month_inputs
from .services.finance_inputs import original_month_input
from .services.month_results import preview_month_result
from .services.operations import _project_lock


SPECS = {"close_month":(CLOSE_REQUIRED, CLOSE_OPTIONAL), "register_cost":(COST_ENTRY, ())}
EVIDENCE = ("period_month", "income_basis", "labor_basis", "expense_basis", "source_digest", "source_issue")


def close_expense_lines(policy, sources, states):
    lines = sources.expense_lines(states)
    for fact, line in zip(sources.expenses, lines):
        system = fact.row.source_system_code
        if system not in ("MBOSS_REIMBURSEMENT", "FIN_MANUAL_EXPENSE"):
            continue
        fields = {}
        try:
            target = expense_target(policy, fact.row.pk, system)
            if target:
                view, original, _ = target
                fields = policy.read_fields(view.resource_code, "view", original)
        except PolicyDenied:
            pass
        manual = system == "FIN_MANUAL_EXPENSE"
        required = {"document": ("voucher_no",), "line": ("voucher_line" if manual else "approved_line_no",),
                    "category": ("expense_subject" if manual else "expense_category_code",),
                    "amount": ("amount" if manual else "paid_amount",),
                    "revision": ("revision_no" if manual else "lines",),
                    "payment": ("source_reference",) if manual else ("paid_on","payment_reference","approved_line_no")}
        if not manual and fact.share_id:
            required["amount"] += ("share_amount",)
        for key, needed in required.items():
            if any(fields.get(k) != "PLAIN" for k in needed):
                line[key] = "" if key == "payment" else "信息受限"
    return lines


def pending_labor_rows(policy, sources):
    """只读取本品牌本期可采用、且当前经办人可查的项目分摊行。"""
    view = LaborShares()
    view.policy = policy
    eligible = view.queryset().filter(project_id=sources.version.project_id, source__batch_id__in=sources.labor)
    return view, policy.scope(view.resource_code, "view").filter(eligible)


def preview_fields(policy, version):
    """按业务月份的项目部门取得月结结果明文权，试算时尚无结果记录。"""
    try:
        states = policy.read_fields("pm.month_result", "view", Ownership(department_id=version.department_id))
    except PolicyDenied:
        return ()
    return tuple(key for key in RESULT_MONEY if states.get(key) == "PLAIN")


def period(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        month = date.fromisoformat(value + "-01" if len(value) == 7 else value)
        if month.day != 1 or month.year == 9999:
            raise ValueError
        return month
    except ValueError:
        raise ValidationError("请选择有效的归属月份。")


class ClosePagination(APIPagination):
    allowed_query_params = (*APIPagination.allowed_query_params, "period_month")


class CloseReviews(BusinessListView):
    resource_code = "pm.close_review"
    pagination_class = ClosePagination

    def queryset(self):
        value = self.request.query_params.get("period_month")
        if value is not None:
            self.policy.require_query_fields(self.resource_code, "view", ("period_month",))
        self.month = period(value) if value is not None else timezone.localdate().replace(day=1)
        return month_versions(self.month)

    def present(self, row, *, detail=False):
        sources = ClosingSources(row, self.month)
        result = self.policy.project(self.resource_code, "view", row, sources.summary())
        states = self.policy.read_fields(self.resource_code, "view", row)
        # 台账可见时可以定位关联，但原单金额、名称和版本须在原单授权下回读。
        if not self.request.user.is_superuser:
            if states.get("income_basis") == "PLAIN":
                result["income_basis"] = "；".join(str(r.pk) for r in sources.income)
            if states.get("expense_basis") == "PLAIN":
                result["expense_basis"] = "；".join([*(str(f.row.pk) for f in sources.expenses),
                    *([f"月度财务输入 {sources.finance.pk}"] if sources.finance else [])])
        read_costs = all(states.get(k) == "PLAIN" for k in COST_ENTRY)
        commands = command_projection(self.policy, self.resource_code, row, SPECS, available=lambda action:
            read_costs if action == "register_cost" else not sources.issues and all(states[k] == "PLAIN" for k in EVIDENCE))
        if detail and states.get("source_issue") == "PLAIN":
            result["has_source_issues"] = bool(sources.issues)
        if detail and states.get("labor_basis") == "PLAIN" and sources.labor:
            try:
                view, rows = pending_labor_rows(self.policy, sources)
            except PolicyDenied:
                pass
            else:
                result["pending_labor"] = [self.policy.project(view.resource_code, "view", line, {
                    "id": line.pk, "allocation_batch_id": line.source.batch_id, "allocated_amount": True,
                }, plain_loaders={"allocated_amount": lambda r: r.allocated_amount}) for line in rows.order_by("pk")]
        if detail and read_costs:
            latest, current = month_inputs(row.project, self.month)
            cost_source = original_month_input(current, includes_cost_entry=True)
            result["cost_entry"] = dict(finance_version=latest.revision_no if latest else 0,
                base_cost=str(current.base_cost) if current and current.base_cost is not None else None,
                expense_percent=format((current.expense_rate * 100).normalize(), "f") if current and current.expense_rate is not None else None,
                cost_reference=(cost_source.source_reference or "") if cost_source and cost_source.base_cost is not None else "")
            metric = sources.cost_metric or current_metric(row.project_id, self.month)
            if metric:
                try:
                    self.policy.require_object("pm.month_metric", "view", metric)
                    metric_fields = self.policy.read_fields("pm.month_metric", "view", metric)
                    if all(metric_fields.get(k) == "PLAIN" for k in ("final_gsv", "period_month")):
                        result["cost_entry"]["project_gsv"] = str(metric.final_gsv) if metric.final_gsv is not None else None
                except PolicyDenied:
                    pass
            if current and ("project_gsv" in result["cost_entry"] or not current.expense_rate):
                try:
                    variable, total = cost_parts(current, metric)
                except ValidationError:
                    variable = total = None
                result["cost_entry"].update(variable_cost=str(variable) if variable is not None else None,
                                            total_cost=str(total) if total is not None else None)
        if detail and "close_month" in commands["actions"]:
            result["can_preview_amounts"] = bool(preview_fields(self.policy, row))
        if detail and states.get("expense_basis") == "PLAIN":
            result["expense_lines"] = (sources.expense_lines(states) if self.request.user.is_superuser else
                                       close_expense_lines(self.policy, sources, states))
            # 经理汇总供对照。实际采用的金额仍由同一组财务原行进入试算和正式月结。
            try:
                _, sales_fields, sales_report = project_sales_month_access(self.policy, row.project, self.month)
            except PolicyDenied:
                sales_report = None
            if sales_report is not None:
                reported = {"amount": format(sales_report.sales_expense, ".2f")}
                if "expense_version" in sales_fields:
                    reported["revision"] = sales_report.revision_no
                if "sales_reference" in sales_fields:
                    reported["reference"] = sales_report.source_reference
                result["manager_sales_report"] = reported
                record_read(actor=self.request.user, resource="pm.project", action="view", target=row.project_id)
            if sources.finance:
                result["monthly_costs"] = {key: format(value, ".2f") for key, value in (
                    ("base_cost", sources.finance.base_cost), ("sales_expense", sources.finance.sales_expense))
                    if value is not None}
        return {**result, **commands}


class CloseDocuments(CloseReviews):
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk, field):
        validate_query(request, ("period_month",))
        if field not in ("income_basis", "expense_basis", "labor_basis", "base_result_id") or not request.query_params.get("period_month"):
            raise PolicyDenied("field")
        version = related(self.policy, self.resource_code, self.queryset(), pk=pk)
        states = self.policy.read_fields(self.resource_code, "view", version)
        if states.get(field) != "PLAIN":
            raise PolicyDenied("field")
        sources = ClosingSources(version, self.month)
        documents = []
        if field == "income_basis":
            for row in sources.income:
                try:
                    values = project_source(self.policy, "finance.income", row, {"settlement_no": row.financial_record_key,
                        "revision_no": row.revision_no, "settlement_amount": row.settlement_amount,
                        "business_period_month": row.business_period_month})
                except PolicyDenied:
                    continue
                if values:
                    documents.append(doc("结算收入", values))
        elif field == "labor_basis":
            try:
                view, rows = pending_labor_rows(self.policy, sources)
                for row in rows:
                    values = project_source(self.policy, view.resource_code, row, {"period_month": row.source.batch.period_month,
                        "revision_no": row.source.batch.revision_no, "allocated_amount": row.allocated_amount})
                    if values:
                        documents.append(doc("项目人工分摊", values))
            except PolicyDenied:
                pass
            from apps.finance.services.commission_costs import postings
            for posting in postings(version.project_id, self.month).filter(pk__in=sources.commission_ids):
                try:
                    values = project_source(self.policy, "finance.settings", posting.item, {"cost_month": posting.cost_month,
                        "performance_month": posting.performance_month, "revision": posting.revision})
                except PolicyDenied:
                    continue
                if values:
                    documents.append(doc("利润提成归属单", values))
        elif field == "base_result_id" and sources.previous:
            row = sources.previous
            try:
                values = project_source(self.policy, "pm.month_result", row, {"period_month": row.period_month,
                    "revision_no": row.revision_no, "profit_amount": row.profit_amount})
            except PolicyDenied:
                values = {}
            if values:
                documents.append(doc("已确认项目月结", values))
        elif field == "expense_basis":
            for fact in sources.expenses:
                try:
                    target = expense_target(self.policy, fact.row.pk, fact.row.source_system_code)
                    if not target:
                        if fact.row.source_system_code not in ("MBOSS_REIMBURSEMENT","FIN_MANUAL_EXPENSE"):
                            # 外部费用输入由月结的费用依据字段授权，系统没有另一张内部报销或手录原单。
                            documents.append(doc("外部费用原单", {"source_record_key": fact.row.source_record_key,
                                "source_line_key": fact.row.source_line_key, "revision_no": fact.row.revision_no,
                                "amount": fact.amount}))
                        continue
                    view, record, title = target
                    facts = {"voucher_no": record.voucher_no}
                    if hasattr(record, "voucher_line"):
                        facts.update(voucher_line=record.voucher_line, revision_no=record.revision_no)
                    values = project_source(self.policy, view.resource_code, record, facts)
                except PolicyDenied:
                    continue
                if values.get("voucher_no"):
                    documents.append(doc(title, values))
            if sources.finance and all(states.get(k) == "PLAIN" for k in COST_ENTRY):
                documents.append(doc("月度财务输入", {"period_month": self.month, "revision_no": sources.finance.revision_no,
                    "base_cost": sources.finance.base_cost, "sales_expense": sources.finance.sales_expense}))
        record_read(actor=request.user, resource=self.resource_code, action="view", target=pk)
        return Response({"documents": documents}, headers={"Cache-Control": "private, no-store"})


class CloseReviewDetail(CloseReviews):
    """表单只读取指定业务月有效且可见的项目版本，同时返回当前可用动作。"""
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request, ("period_month",))
        if "period_month" not in request.query_params:
            raise ValidationError("请指定核对月份。")
        version = related(self.policy, self.resource_code, self.queryset(), pk=pk)
        result = self.present(version, detail=True)
        record_read(actor=request.user, resource=self.resource_code, action="view", target=pk)
        return Response(result, headers={"Cache-Control": "private, no-store"})


class PendingLaborSource(CloseReviews):
    """按核对版本重新验证月份、来源和原行的访问权。"""
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, pk, line_id):
        validate_query(request, ("period_month",))
        if "period_month" not in request.query_params:
            raise ValidationError("请指定核对月份。")
        version = related(self.policy, self.resource_code, self.queryset(), pk=pk)
        if self.policy.read_fields(self.resource_code, "view", version).get("labor_basis") != "PLAIN":
            raise PolicyDenied("field")
        view, rows = pending_labor_rows(self.policy, ClosingSources(version, self.month))
        line = rows.filter(pk=line_id).first()
        if not line or self.policy.read_fields(view.resource_code, "view", line).get("id") != "PLAIN":
            raise PolicyDenied()
        view.request = request
        view.prepare_page([line])
        record_read(actor=request.user, resource=view.resource_code, action="view", target=line.pk)
        return Response(view.present(line), headers={"Cache-Control": "private, no-store"})


class ClosePreview(ResourceAPIView):
    """经办权允许提交费用分类，结果字段读权决定哪些试算金额可返回。"""
    resource_code = "pm.close_review"
    action_map = {"post": "close_month"}

    @report_snapshot()
    def post(self, request, pk):
        validate_query(request)
        data = request.data
        required = {"period_month", "source_digest", "sales_treatment"}
        if not isinstance(data, dict) or required - data.keys() or data.keys() - required - COMPONENTS.keys():
            raise ValidationError("请核对试算所需的月份、来源和费用用途。")
        month = period(data["period_month"])
        row = related(self.policy, self.resource_code, month_versions(month), pk=pk)
        self.policy.require_write_fields(self.resource_code, self.action, row, (*data.keys(), "cost_scope"))
        states = self.policy.read_fields(self.resource_code, "view", row)
        fields = preview_fields(self.policy, row)
        if not fields or any(states.get(key) != "PLAIN" for key in EVIDENCE):
            raise PolicyDenied("field")
        amounts = preview_month_result(**ClosingSources(row, month).calculation_inputs(data))
        record_read(actor=request.user, resource=self.resource_code, action="preview", target=pk)
        return Response({"amounts": {key: format(amounts[key], ".2f") for key in fields}},
                        headers={"Cache-Control": "private, no-store"})


class CloseCommand(RowCommand):
    resource_code = "pm.close_review"
    specs = SPECS

    def get_queryset(self):
        return ProjectVersion.objects.all()

    def apply(self, context, row, data):
        states = context.read_fields(self.resource_code, "view", row)
        fields = COST_ENTRY if self.action == "register_cost" else EVIDENCE
        if any(states[k] != "PLAIN" for k in fields):
            raise PolicyDenied("field")
        _project_lock(row.project_id)
        month = period(data["period_month"])
        if not month_versions(month).filter(pk=row.pk).exists():
            raise ValidationError("该月最新项目版本已变化，请刷新后重新核对。")
        if self.action == "register_cost":
            return register_cost(row.project, month, data["finance_version"], data["base_cost"], data["expense_percent"],
                                 data["cost_reference"], context.current_user().pk)
        return ClosingSources(row, month).close(data,context.current_user().pk)


urlpatterns = [path("close-reviews/", CloseReviews.as_view()),
               path("close-reviews/<int:pk>/sources/<slug:field>/", CloseDocuments.as_view()),
               path("close-reviews/<int:pk>/labor/<int:line_id>/", PendingLaborSource.as_view()),
               path("close-reviews/<int:pk>/", CloseReviewDetail.as_view()),
               path("close-reviews/<int:pk>/preview/", ClosePreview.as_view()),
               path("close-reviews/<int:pk>/close_month/", CloseCommand.as_view(action_map={"post":"close_month"})),
               path("close-reviews/<int:pk>/register_cost/", CloseCommand.as_view(action_map={"post":"register_cost"}))] + source_detail_urls
