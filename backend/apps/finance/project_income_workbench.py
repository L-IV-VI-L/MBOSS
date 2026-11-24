"""项目月收入只读台账。先限定当月项目，再按各来源的实际归属和字段投影。"""
from functools import lru_cache
import re
from django.core.exceptions import ValidationError
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.utils.timezone import localdate
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.pm.models import Project
from apps.pm.services.close_review import month_versions
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from .income_workbench import report_month
from .project_income_declaration import RESOURCE
from .services.maintenance import date_value
from .services.project_income_finance import currently_allocatable, finance_sources, receivable_values, settlement_values
from .services.receivables import receivable_payload
from .services.project_income_sources import get_project_sources
from .services.reconciliation import last_day


def plain(states, *fields):
    return all(states.get(field) == "PLAIN" for field in fields)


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


def _filter_projects(policy, rows, query):
    """按月末快照筛选。来源授权仍按项目当前归属核对，与台账行的投影一致。"""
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
    if not can_department and name is None:
        return rows, options
    projects = policy.scope("pm.project", "view").filter(Project.objects.all())
    visible = rows.filter(project_id__in=projects.order_by().values("pk"))
    if can_department:
        # 一个部门可能因改名出现多种历史快照；选本月有权看到的最近一条作为下拉标签。
        choices = visible.annotate(department_row=Window(
            expression=RowNumber(), partition_by=[F("department_id")],
            order_by=[F("effective_from_at").desc(), F("pk").desc()],
        )).filter(department_row=1).order_by("department_name_snapshot", "department_id")
        options["departments"] = [
            {"id": pk, "name": label} for pk, label in
            choices.values_list("department_id", "department_name_snapshot")
        ]
    if name is None and department is None:
        return rows, options
    if name is not None:
        visible = visible.filter(project_name_snapshot__icontains=name)
    if department is not None:
        visible = visible.filter(department_id=department)
    return visible, options


class IncomeRow:
    """来源权限与报表权限取交集。汇总、状态和原单行都沿用这次的判断。"""
    def __init__(self, policy, source_states, version, month, as_of, project, settlements, debts, movements):
        self.policy = policy
        self.version = version
        self.month = month
        self.as_of = as_of
        self.project = project
        self.settlements = settlements
        self.debts = debts
        self.movements = movements
        self.output = policy.read_fields(RESOURCE, "view", version)
        current_dept = version.project.department_id
        self.pm = source_states("pm.project", current_dept)
        metric_dept = project["metric_department_id"] or version.department_id
        self.metric = source_states("pm.month_metric", metric_dept)
        self.income = source_states("finance.income", current_dept)
        self.ar = source_states("finance.receivable", current_dept)
        self.receipt = source_states("finance.receipt", current_dept)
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
            self.expose(field, self.project[field], plain(self.pm, "target_month", source))
        self.expose("actual_gsv", self.project["actual_gsv"], plain(self.metric, "period_month", "final_gsv"))
        self.expose("penalty_amount", self.project["penalty_amount"])
        financial = settlement_values(self.settlements)
        settlement_visible = plain(self.income, "business_period_month", "status_code")
        for field, source in (("actual_settlement", "settlement_amount"), ("recognized_income", "recognized_income_amount")):
            self.expose(field, financial[field], settlement_visible and plain(self.income, source))
        self.expose("income_status", financial["income_status"], self.visible("recognized_income"))
        received = receivable_values(self.debts, self.as_of)
        linked = settlement_visible and plain(self.ar, "settlement_feedback_id", "status_code", "recognized_on")
        payments = plain(self.ar, "movements", "kind", "amount", "effective_on")
        self.expose("received_amount", received["received_amount"], linked and payments)
        self.expose("remaining_amount", received["remaining_amount"], linked and plain(self.ar, "balance"))
        self.expose("payment_status", received["payment_status"], self.visible("received_amount", "remaining_amount"))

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
            for key, amount in (("recognized_income", record.recognized_income_amount),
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
                (debt_title, self.receivable_evidence(allocatable_ids))) if rows]
        return result


class ProjectIncomeLedger(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk=None):
        detail = pk is not None
        if "period_month" in request.query_params:
            self.policy.require_query_fields(RESOURCE, "view", ("period_month",))
        month = report_month(request)
        # 独立截至日只用于回款余额和来源回查；项目归属、经营和收入仍取所选业务月。
        cutoff = request.query_params.get("as_of")
        as_of = date_value(cutoff) if cutoff is not None else last_day(month)
        if cutoff is not None and as_of.isoformat() != cutoff:
            raise ValidationError("回款截至日格式应为 YYYY-MM-DD。")
        rows = self.policy.scope(RESOURCE, "view").filter(month_versions(month)).order_by("project_id")
        if detail:
            validate_query(request, ("period_month", "as_of"))
            version = rows.filter(project_id=pk).first()
            if version is None:
                raise PolicyDenied()
            versions = [version]
        else:
            pager = APIPagination()
            pager.allowed_query_params = (*pager.allowed_query_params, "period_month", "as_of",
                                          "project_name", "department_id")
            validate_query(request, pager.allowed_query_params)
            rows, options = _filter_projects(self.policy, rows, request.query_params)
            versions = pager.paginate_queryset(rows, request)
        projects = get_project_sources(versions, month, detail=detail)
        settlements, debts, movements = finance_sources(list(projects), month, as_of, detail=detail)

        @lru_cache(maxsize=None)
        def source_states(code, department_id):
            try:
                return self.policy.read_fields(code, "view", Ownership(department_id=department_id))
            except PolicyDenied:
                return {}

        reports = []
        candidates = []
        for version in versions:
            key = version.project_id
            row = IncomeRow(self.policy, source_states, version, month, as_of, projects[key],
                            settlements[key], debts[key], movements)
            row.prepare()
            reports.append(row)
            if row.can_confirm_payment():
                candidates.extend(debt for debt in row.debts if money.d(receivable_payload(debt, as_of)["balance"]) > money.ZERO)
        # 历史金额维持所选截至日。入口同时要求单据在该日未清、今天仍有额度且经办人有核销授权。
        eligible_ids = currently_allocatable(candidates, localdate())
        result = [row.present(detail, eligible_ids) for row in reports]
        if detail:
            return Response(result[0])
        response = pager.get_paginated_response(result)
        response.data["filter_options"] = options
        return response
