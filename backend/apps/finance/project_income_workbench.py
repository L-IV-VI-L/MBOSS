"""项目月收入只读台账。先限定当月项目，再按各来源的实际归属和字段投影。"""
from functools import lru_cache
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby, islice
import re
from django.core.exceptions import ValidationError
from django.db.models import F, Value, Window
from django.db.models.functions import RowNumber
from django.utils.timezone import localdate
from rest_framework.response import Response
from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.pm.models import Project, ProjectVersion
from apps.pm.services.close_review import month_versions
from apps.pm.services.revenue_estimates import contract_month_layout
from apps.pm.workbench_params import MAX_RANGE_MONTHS, report_months
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from .project_income_declaration import RESOURCE
from .services.maintenance import date_value
from .services.invoice_progress import INVOICE_FIELDS, SETTLEMENT_FIELDS, invoice_progress
from .services import manual_expenses
from .services.project_income_finance import currently_allocatable, finance_sources, receivable_values, settlement_sources, settlement_values
from .services.receivables import receivable_payload
from .services.project_income_sources import get_project_sources
from .services.reconciliation import last_day


def plain(states, *fields):
    return all(states.get(field) == "PLAIN" for field in fields)


STATUS_CHOICES = {
    "income_status": {"pending": "待确认", "review": "待核对", "confirmed": "已确认"},
    "payment_status": {"none": "无已确认关联应收", "unpaid": "未核销", "partial": "部分核销", "paid": "已结清"},
    "invoice_status": {"none": "无已确认结算", "independent": "仅独立开票", "zero": "无需开票", "pending": "待开票",
                       "partial": "部分开票", "credited": "全冲待重开", "complete": "已开齐", "reissued": "补开完成", "review": "待核对"},
}
STATUS_FIELDS = {
    "income_status": {RESOURCE: ("income_status", "recognized_income"),
                      "finance.income": ("settled_at", "status_code", "settlement_amount")},
    "payment_status": {RESOURCE: ("payment_status", "received_amount", "remaining_amount"),
                       "finance.income": ("business_period_month", "status_code"),
                       "finance.receivable": ("settlement_feedback_id", "status_code", "recognized_on",
                                              "movements", "kind", "amount", "effective_on", "balance")},
    "invoice_status": {RESOURCE: ("invoice_status", "effective_invoice_amount", "remaining_invoice_amount"),
                       "finance.income": SETTLEMENT_FIELDS, "finance.invoice": INVOICE_FIELDS},
}


def status_filters(policy, query):
    options, selected = {}, {}
    for field, choices in STATUS_CHOICES.items():
        try:
            for resource, keys in STATUS_FIELDS[field].items():
                policy.require_query_fields(resource, "view", keys)
        except PolicyDenied as error:
            if field in query or error.reason not in {"action", "field", "module"}:
                raise
            continue
        options[field] = choices
        if field in query:
            if query[field] not in choices:
                raise ValidationError("请选择有效的财务状态。")
            selected[field] = choices[query[field]]
    return options, selected


def _can_filter(policy, report_field, source_field):
    """筛选需要台账及来源字段在各自完整授权范围内均为明文。"""
    try:
        policy.require_query_fields(RESOURCE, "view", (report_field,))
        policy.require_query_fields("pm.project", "view", (source_field,))
    except PolicyDenied as error:
        if error.reason not in {"action", "field", "module"}:
            raise
        return False
    return True


def _union(parts):
    """在计数与分页前保留每一个项目月份；单月无需生成联合查询。"""
    return parts[0].union(*parts[1:], all=True) if len(parts) > 1 else parts[0]


def _filter_projects(policy, allowed_versions, months, query):
    """各月独立选最新快照，再按同次请求的台账与项目来源授权筛选。"""
    name = query.get("project_name")
    department = query.get("department_id")
    if name is not None:
        name = name.strip()
        if not 1 <= len(name) <= 128:
            raise ValidationError("项目名称应为 1 至 128 个字符。")
    if department is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", department) or int(department) >= 2**63:
            raise ValidationError("请选择有效的部门。")
        department = int(department)

    can_name = _can_filter(policy, "project_name", "name")
    can_department = _can_filter(policy, "department_name", "department_id")
    if (name is not None and not can_name) or (department is not None and not can_department):
        raise PolicyDenied("field")

    options = {"project_name": can_name, "departments": []}
    source_projects = None
    if can_department or name is not None:
        source_projects = policy.scope("pm.project", "view").filter(Project.objects.all()).order_by().values("pk")
    parts, choices = [], []
    for index, month in enumerate(months):
        rows = month_versions(month).order_by().filter(pk__in=allowed_versions.order_by().values("pk"))
        rows = rows.annotate(month_index=Value(index))
        visible = rows.filter(project_id__in=source_projects) if source_projects is not None else rows
        if can_department:
            # 先收集各月该角色能读的部门，用本月最后的名称快照显示候选。
            latest = visible.annotate(department_row=Window(
                expression=RowNumber(), partition_by=[F("department_id")],
                order_by=[F("effective_from_at").desc(), F("pk").desc()],
            )).filter(department_row=1)
            choices.append(latest.values_list("month_index", "department_id", "department_name_snapshot"))
        if name is not None or department is not None:
            rows = visible
            if name is not None:
                rows = rows.filter(project_name_snapshot__icontains=name)
            if department is not None:
                rows = rows.filter(department_id=department)
        parts.append(rows.values_list("month_index", "project_id", "pk"))
    if choices:
        # 保留数据库的部门名称排序；同一部门取本人最近可见月份的标签。
        all_choices = list(_union(choices).order_by("department_name_snapshot", "department_id"))
        latest_month = {}
        for index, pk, _ in all_choices:
            if pk not in latest_month or index > latest_month[pk]:
                latest_month[pk] = index
        options["departments"] = [{"id": pk, "name": label} for index, pk, label in all_choices if index == latest_month[pk]]
    return _union(parts).order_by("month_index", "project_id"), options


class IncomeRow:
    """来源权限与报表权限取交集。汇总、状态和原单行都沿用这次的判断。"""
    def __init__(self, policy, source_states, version, month, as_of, project, settlements, debts, movements, invoices, *, invoice_basis=False):
        self.policy = policy
        self.version = version
        self.month = month
        self.as_of = as_of
        self.project = project
        self.settlements = settlements
        self.invoice_basis = invoice_basis
        self.debts = debts
        self.movements = movements
        self.invoices = invoices
        self.output = policy.read_fields(RESOURCE, "view", version)
        current_dept = version.project.department_id
        self.pm = source_states("pm.project", current_dept)
        self.budget = source_states("pm.monthly_target", current_dept) if project["calendar_budget"] else None
        metric_dept = project["metric_department_id"] or version.department_id
        self.penalty_scopes = []
        if project["penalty_department_id"]:
            self.penalty_scopes = [source_states("pm.project", dept) for dept in
                                   {current_dept, version.department_id, project["penalty_department_id"]}]
        self.metric = source_states("pm.month_metric", metric_dept)
        # 同月可能有转部门前后分别确认的结算。完整月总额和应收来源须能读取所有相关原单。
        departments = {row.confirmed_department_id or current_dept for row in settlements}
        departments.update(debt.settlement_feedback.confirmed_department_id or current_dept for debt in debts)
        per_department = [source_states("finance.income", pk) for pk in sorted(departments or {current_dept})]
        self.income = {key: "PLAIN" for key in per_department[0] if all(plain(states, key) for states in per_department)}
        self.ar = source_states("finance.receivable", current_dept)
        self.receipt = source_states("finance.receipt", current_dept)
        self.invoice_fields = source_states("finance.invoice", current_dept)
        self.can_read_invoice = plain(self.invoice_fields, *INVOICE_FIELDS) and all(
            plain(source_states("finance.income", pk or current_dept), *SETTLEMENT_FIELDS)
            for pk in invoices.source_departments | {current_dept})
        self.values = {"id": version.project_id, "period_month": month}

    def expose(self, field, value, permitted=True):
        if permitted and self.output.get(field) != "HIDDEN":
            self.values[field] = value

    def visible(self, *keys):
        return all(key in self.values and self.output[key] == "PLAIN" for key in keys)

    def prepare(self):
        for field, source in (("department_name", "department_id"), ("project_name", "name"), ("project_code", "project_code")):
            self.expose(field, self.project[field], plain(self.pm, source))
        for field, source in (("planned_gsv", "target_gsv"), ("planned_settlement", "target_settlement")):
            permitted = (plain(self.pm, "target_month", source) if self.budget is None
                         else plain(self.budget, "project_id", "period_month", "is_effective", source))
            self.expose(field, self.project[field], permitted)
        self.expose("actual_gsv", self.project["actual_gsv"], plain(self.metric, "period_month", "final_gsv"))
        self.expose("penalty_amount", self.project["penalty_amount"],
                    all(plain(scope, "penalty_month", "project_penalty") for scope in self.penalty_scopes))
        financial = settlement_values(self.settlements, invoice_basis=self.invoice_basis)
        date_field = "business_period_month" if self.invoice_basis else "settled_at"
        income_field = "recognized_income_amount" if self.invoice_basis else "settlement_amount"
        settlement_visible = plain(self.income, date_field, "status_code")
        for field, source in (("actual_settlement", "settlement_amount"), ("recognized_income", income_field)):
            self.expose(field, financial[field], settlement_visible and plain(self.income, source))
        self.expose("income_status", financial["income_status"], self.visible("recognized_income"))
        received = receivable_values(self.debts, self.as_of)
        linked = plain(self.income, "business_period_month", "status_code") and plain(self.ar, "settlement_feedback_id", "status_code", "recognized_on")
        payments = plain(self.ar, "movements", "kind", "amount", "effective_on")
        self.expose("received_amount", received["received_amount"], linked and payments)
        self.expose("remaining_amount", received["remaining_amount"], linked and plain(self.ar, "balance"))
        self.expose("payment_status", received["payment_status"], self.visible("received_amount", "remaining_amount"))
        if self.can_read_invoice:
            invoice = self.invoices.values()
            for field in ("effective_invoice_amount", "remaining_invoice_amount", "independent_invoice_amount"):
                self.expose(field, invoice[field])
            self.expose("invoice_status", invoice["invoice_status"],
                        self.visible("effective_invoice_amount", "remaining_invoice_amount"))

    def invoice_evidence(self):
        if not self.can_read_invoice:
            return []
        result = []
        def add(entries, field, source_no=None):
            if not self.visible(field):
                return
            for doc, amount in entries:
                item = {"source_type": "关联结算开票" if source_no else "独立开票", field: money.fmt(amount)}
                for key, permission, value in (("source_id", "id", doc.pk), ("document_no", "invoice_no", doc.invoice_no),
                                              ("revision_no", "revision_no", doc.revision_no), ("issued_on", "issued_on", doc.issued_on)):
                    if plain(self.invoice_fields, permission):
                        item[key] = value
                if "source_id" in item:
                    item["source_resource"] = "finance.invoice"
                if source_no:
                    item["settlement_no"] = source_no
                result.append(item)
        for line in self.invoices.settlements.values():
            add(line.entries, "effective_invoice_amount", line.settlement.financial_record_key)
        add(self.invoices.independent, "independent_invoice_amount")
        return result

    def can_confirm_payment(self):
        """同项目各应收共用当前部门的核销授权，动作提示同样受余额与依据读取权限限制。"""
        if not plain(self.output, "evidence") or not self.visible("remaining_amount"):
            return False
        remaining = self.values["remaining_amount"]
        if remaining is None or money.d(remaining) <= money.ZERO:
            return False
        try:
            self.policy.require_write_fields("finance.receivable", "allocate",
                Ownership(department_id=self.version.project.department_id), ("receipt_id", "effective_on", "amount"))
        except PolicyDenied:
            return False
        return True

    def project_evidence(self):
        """项目目标两项可以独立披露；按实际采用同一来源行合并。"""
        rows = {}
        for field, source in self.project["sources"].items():
            if field == "department_name":
                names = {k: self.values[k] for k in ("department_name", "project_name", "project_code") if self.visible(k)}
                if names:
                    line = {**source, **names}
                    if not plain(self.pm, "expected_revision_no"):
                        line.pop("revision_no", None)
                    rows[(source["source_type"], source["source_id"])] = line
                continue
            if not self.visible(field):
                continue
            line = rows.setdefault((source["source_type"], source["source_id"]), dict(source))
            line[field] = self.values[field]
            if self.budget is not None and field in ("planned_gsv", "planned_settlement") and not plain(self.budget, "revision_no"):
                line.pop("revision_no", None)
            if field == "penalty_amount" and self.penalty_scopes:
                for column, permission in (("source_reference", "penalty_reference"), ("revision_no", "penalty_version")):
                    if not all(plain(scope, permission) for scope in self.penalty_scopes):
                        line.pop(column, None)
            if field == "actual_gsv":
                for column, permission in (("source_reference", "source_summary"), ("document_no", "source_record_key"),
                                           ("source_line", "source_line_key"), ("source_version", "source_version"),
                                           ("revision_no", "revision_no")):
                    if not plain(self.metric, permission):
                        line.pop(column, None)
        return list(rows.values())

    def settlement_evidence(self):
        rows = []
        if not (self.visible("recognized_income") or self.visible("actual_settlement")):
            return rows
        for record in self.settlements:
            row = {"source_type": "已确认结算", "source_resource": "finance.income", "source_id": record.pk}
            for evidence, source, value in (("document_no", "settlement_no", record.financial_record_key),
                                           ("revision_no", "revision_no", record.revision_no),
                                           ("source_reference", "source_reference", record.source_reference)):
                if plain(self.income, source):
                    row[evidence] = value
            if plain(self.income, "settled_at"):
                row["settled_at"] = record.occurred_at
            for key, amount in (("recognized_income", record.recognized_income_amount if self.invoice_basis else record.settlement_amount),
                                ("actual_settlement", record.settlement_amount)):
                if self.visible(key):
                    row[key] = money.fmt(amount) if amount is not None else None
            rows.append(row)
        return rows

    def receivable_evidence(self, allocatable_ids):
        rows = []
        receipts = {}
        if not (self.visible("received_amount") or self.visible("remaining_amount")):
            return rows
        for debt in self.debts:
            row = {"source_type": "正式应收", "source_resource": "finance.receivable", "source_id": debt.pk,
                   "as_of": self.as_of.isoformat(), "settlement_feedback_id": debt.settlement_feedback_id}
            if plain(self.ar, "receivable_no"):
                row["document_no"] = debt.receivable_no
            amounts = receivable_values([debt], self.as_of)
            for key in ("received_amount", "remaining_amount"):
                if self.visible(key):
                    row[key] = amounts[key]
            if debt.pk in allocatable_ids:
                row["can_allocate"] = True
            rows.append(row)
            if self.visible("received_amount"):
                for move in self.movements[debt.pk]:
                    movement = {"source_type": "核销" if move.kind == "ALLOCATE" else "核销冲回", "source_id": move.pk,
                                "receivable_id": debt.pk, "effective_on": move.effective_on, "amount": money.fmt(move.amount)}
                    if move.original_id and plain(self.ar, "allocation_id"):
                        movement["allocation_id"] = move.original_id
                    if move.refund_id and move.kind == "REVERSE" and plain(self.ar, "refund_id"):
                        movement["refund_id"] = move.refund_id
                    if plain(self.ar, "receipt_id") and plain(self.receipt, "id") and move.receipt.project_id == self.version.project_id:
                        movement["receipt_id"] = move.receipt_id
                        # 到账原单与核销流水各有编号。分次核销或冲回共用凭据时，原单只列一行。
                        source = receipts.setdefault(move.receipt_id, {"source_type":"到账凭据",
                            "source_resource":"finance.receipt", "source_id":move.receipt_id})
                        if plain(self.receipt, "financial_record_key"):
                            movement["document_no"] = move.receipt.financial_record_key
                            source["document_no"] = move.receipt.financial_record_key
                    rows.append(movement)
        return [*rows, *receipts.values()]

    def present(self, detail, allocatable_ids):
        show_evidence = detail and plain(self.output, "evidence")
        if show_evidence:
            self.values["evidence"] = True
        result = self.policy.project(RESOURCE, "view", self.version, self.values)
        if any(debt.pk in allocatable_ids for debt in self.debts):
            result["can_allocate"] = True
        if show_evidence:
            # 先用声明字段执行受保护读取和审计，再按前面已通过的字段投影每条明细。
            result.pop("evidence")
            debt_title = ("截至月末的应收与核销依据" if self.as_of == last_day(self.month)
                          else f"截至 {self.as_of.isoformat()} 的应收与核销依据")
            result["sections"] = [{"title": title, "rows": rows} for title, rows in (
                ("项目与经营依据", self.project_evidence()), ("结算依据", self.settlement_evidence()),
                ("结算业务月开票原单", self.invoice_evidence()),
                (debt_title, self.receivable_evidence(allocatable_ids))) if rows]
        return result


class ProjectIncomeLedger(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}
    include_receipt_movements = True
    invoice_basis = False

    @projected_list
    def get(self, request, pk=None):
        return self.read_report(request, pk)

    def read_report(self, request, pk):
        detail = pk is not None
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params, "period_month", "end_month", "as_of",
                                      "project_name", "department_id", *STATUS_CHOICES)
        validate_query(request, ("period_month", "as_of") if detail else pager.allowed_query_params)
        try:
            self.policy.require_query_fields(RESOURCE, "view", ("period_month",))
            can_query_month = True
        except PolicyDenied as error:
            if error.reason != "field" or "period_month" in request.query_params or "end_month" in request.query_params:
                raise
            can_query_month = False
        months = report_months(request)
        # 独立截至日只用于回款余额和来源回查；项目归属、经营和收入仍取所选业务月。
        cutoff = request.query_params.get("as_of")
        as_of = date_value(cutoff) if cutoff is not None else None
        if cutoff is not None and as_of.isoformat() != cutoff:
            raise ValidationError("回款截至日格式应为 YYYY-MM-DD。")

        @lru_cache(maxsize=None)
        def source_states(code, department_id):
            try:
                return self.policy.read_fields(code, "view", Ownership(department_id=department_id))
            except PolicyDenied:
                return {}

        scope = self.policy.scope(RESOURCE, "view")
        if detail:
            month = months[0]
            version = scope.filter(month_versions(month)).filter(project_id=pk).first()
            if version is None:
                raise PolicyDenied()
            return Response(self.month_rows([version], month, as_of or last_day(month), source_states, detail=True)[0])

        allowed = scope.filter(ProjectVersion.objects.all())
        keys, options = _filter_projects(self.policy, allowed, months, request.query_params)
        status_options, selected = status_filters(self.policy, request.query_params)
        if selected:
            # 各筛选值采用同一月台账的计算和投影，再对匹配的项目月份计数、分页。
            matched = []
            for index, items in groupby(keys.iterator(chunk_size=100), key=lambda item: item[0]):
                month = months[index]
                while batch := list(islice(items, 100)):
                    versions = allowed.select_related("project").in_bulk([pk for _, _, pk in batch])
                    reports = self.build_rows([versions[pk] for _, _, pk in batch], month, as_of or last_day(month),
                                              source_states, detail=False)
                    matched.extend(key for key, row in zip(batch, reports) if
                                   all(row.visible(field) and row.values[field] == value for field, value in selected.items()))
            keys = matched
        page = pager.paginate_queryset(keys, request)
        versions = allowed.select_related("project").in_bulk({pk for _, _, pk in page})
        result = []
        # 同一项目在不同月份可能使用同一版本。每一组均按该业务月取得来源并选择默认截至日。
        for index, items in groupby(page, key=lambda item: item[0]):
            month = months[index]
            rows = [versions[pk] for _, _, pk in items if pk in versions]
            result.extend(self.month_rows(rows, month, as_of or last_day(month), source_states, detail=False))
        response = pager.get_paginated_response(result)
        response.data["filter_options"] = options
        response.data["status_filters"] = status_options
        response.data["max_range_months"] = MAX_RANGE_MONTHS if can_query_month else 0
        return response

    def month_rows(self, versions, month, as_of, source_states, *, detail):
        reports = self.build_rows(versions, month, as_of, source_states, detail=detail)
        return self.present_rows(reports, detail, source_states)

    def build_rows(self, versions, month, as_of, source_states, *, detail):
        """为一页中的一个业务月读取金额、来源及回款入口。"""
        projects = get_project_sources(versions, month, detail=detail)
        settlements, debts, movements = finance_sources(list(projects), month, as_of, invoice_basis=self.invoice_basis,
                                                        detail=detail and self.include_receipt_movements)
        invoices = invoice_progress(list(projects), month)
        reports = []
        for version in versions:
            key = version.project_id
            row = IncomeRow(self.policy, source_states, version, month, as_of, projects[key],
                            settlements[key], debts[key], movements, invoices[key], invoice_basis=self.invoice_basis)
            row.prepare()
            reports.append(row)
        return reports

    def present_rows(self, reports, detail, source_states):
        candidates = [debt for row in reports if row.can_confirm_payment() for debt in row.debts
                      if money.d(receivable_payload(debt, row.as_of)["balance"]) > money.ZERO]
        # 历史金额维持所选截至日。入口同时要求单据在该日未清、今天仍有额度且经办人有核销授权。
        eligible_ids = currently_allocatable(candidates, localdate())
        return [row.present(detail, eligible_ids) for row in reports]


class InvoiceProjectBasis(ProjectIncomeLedger):
    """开票时读取当月最新确认依据，复用收入台账的月份、部门和原单权限。"""
    # 发票表单采用月末汇总，不加载每笔收付款和冲回流水。
    include_receipt_movements = False
    invoice_basis = True

    @projected_list
    def get(self, request, pk):
        validate_query(request, ("period_month",))
        if "period_month" not in request.query_params:
            raise ValidationError("请指定开票业务月。")
        response = self.read_report(request, pk)
        record_read(actor=request.user, resource=RESOURCE, action="invoice_basis", target=pk)
        response["Cache-Control"] = "private, no-store"
        return response

    def present_rows(self, reports, detail, source_states):
        row, = reports
        ads = list(manual_expenses.rows().filter(project_id=row.version.project_id, period_month=row.month,
            bearer_code="PROJECT", expense_subject="DOUYIN_ADS", confirmed_at__isnull=False,
            newer_confirmed=False).order_by("pk"))
        required = ("id", "project_id", "period_month", "bearer_code", "expense_subject", "amount", "status_code")
        dept = row.version.project.department_id
        scopes = {pk: source_states("finance.manual_expense", pk) for pk in {r.department_id for r in ads} | {dept}}
        row.expose("ad_spend_amount", money.fmt(money.sum_money(r.amount for r in ads)),
                   all(plain(s, *required) for s in scopes.values()))
        cash = settlement_sources([row.version.project_id], row.month)[row.version.project_id]
        row.expose("operating_income_amount", settlement_values(cash)["actual_settlement"],
                   all(plain(source_states("finance.income", pk), "settled_at", "status_code", "settlement_amount")
                       for pk in {r.confirmed_department_id or dept for r in cash} | {dept}))
        fields = ("project_code", "actual_gsv", "penalty_amount", "recognized_income", "income_status",
                  "received_amount", "remaining_amount", "payment_status", "effective_invoice_amount",
                  "remaining_invoice_amount", "independent_invoice_amount", "invoice_status", "ad_spend_amount",
                  "operating_income_amount")
        values = {key: row.values[key] for key in fields if key in row.values}
        result = {"amounts_and_status": self.policy.project(RESOURCE, "view", row.version, values),
                  "period_month": row.month, "payment_as_of": row.as_of}
        if plain(row.output, "evidence"):
            sources = [source for source in row.project_evidence() if "actual_gsv" in source or "penalty_amount" in source]
            sources.extend(row.settlement_evidence())
            sources.extend(row.invoice_evidence())
            if row.visible("ad_spend_amount"):
                for doc in ads:
                    source = {"source_type": "千川费用原单", "source_resource": "finance.manual_expense",
                              "source_id": doc.pk, "ad_spend_amount": money.fmt(doc.amount)}
                    for key, attr in (("document_no", "voucher_no"), ("source_line", "voucher_line"),
                                      ("revision_no", "revision_no"), ("source_reference", "source_reference")):
                        if plain(scopes[doc.department_id], attr):
                            source[key] = getattr(doc, attr)
                    sources.append(source)
            result["sources"] = sources
            # 起止日影响合同分段。月末归属、项目当前归属均有明文权后才显示相应字段。
            historic = source_states("pm.project", row.version.department_id)
            def readable(*keys):
                return plain(historic, *keys) and plain(row.pm, *keys)
            show_fee, show_rate = readable("base_service_fee"), readable("commission_rate")
            if readable("starts_on", "ends_on", "effective_on") and (show_fee or show_rate):
                result["contract_segments"] = self.contracts(row, show_fee, show_rate, readable("plan_version"))
        return [result]

    @staticmethod
    def contracts(row, show_fee, show_rate, show_version):
        """合同中途换版分别展示，缺失或重叠的期间留给经办人核对。"""
        result = []
        for part in contract_month_layout(row.version.project, row.month)["segments"]:
            segment = {"starts_on": part["starts_on"],
                       "ends_on": date.fromisoformat(part["ends_before"]) - timedelta(days=1),
                       "coverage_issue": part["coverage_issue"]}
            if not part["coverage_issue"]:
                terms, = part["terms"]
                if show_version:
                    segment["revision_no"] = terms["revision_no"]
                if show_fee:
                    fee = terms["base_service_fee"]
                    segment["base_service_fee"] = format(Decimal(fee), ".2f") if fee is not None else None
                if show_rate:
                    rate = terms["commission_rate"] if terms["commission_kind"] == "RATE" else None
                    segment["commission_percent"] = format((Decimal(rate) * 100).normalize(), "f") if rate is not None else None
            result.append(segment)
        return result
