"""项目月收入只读台账。先限定当月项目，再按各来源的实际归属和字段投影。"""
from functools import lru_cache
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.pm.services.close_review import month_versions
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from .income_workbench import report_month
from .project_income_declaration import RESOURCE
from .services.project_income_finance import finance_sources, receivable_values, settlement_values
from .services.project_income_sources import get_project_sources
from .services.reconciliation import last_day


def plain(states, *fields):
    return all(states.get(field) == "PLAIN" for field in fields)


class IncomeRow:
    """来源权限与报表权限取交集。汇总、状态和原单行都沿用这次的判断。"""
    def __init__(self, policy, source_states, version, month, project, settlements, debts, movements):
        self.policy = policy
        self.version = version
        self.month = month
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
        received = receivable_values(self.debts, self.month)
        linked = settlement_visible and plain(self.ar, "settlement_feedback_id", "status_code", "recognized_on")
        payments = plain(self.ar, "movements", "kind", "amount", "effective_on")
        self.expose("received_amount", received["received_amount"], linked and payments)
        self.expose("remaining_amount", received["remaining_amount"], linked and plain(self.ar, "balance"))
        self.expose("payment_status", received["payment_status"], self.visible("received_amount", "remaining_amount"))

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

    def receivable_evidence(self):
        rows = []
        receipts = {}
        if not (self.visible("received_amount") or self.visible("remaining_amount")):
            return rows
        for debt in self.debts:
            row = {"source_type": "正式应收", "source_resource": "finance.receivable", "source_id": debt.pk,
                   "as_of": last_day(self.month).isoformat(), "settlement_feedback_id": debt.settlement_feedback_id}
            if plain(self.ar, "receivable_no"):
                row["document_no"] = debt.receivable_no
            amounts = receivable_values([debt], self.month)
            for key in ("received_amount", "remaining_amount"):
                if self.visible(key):
                    row[key] = amounts[key]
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

    def present(self, detail):
        self.prepare()
        show_evidence = detail and plain(self.output, "evidence")
        if show_evidence:
            self.values["evidence"] = True
        result = self.policy.project(RESOURCE, "view", self.version, self.values)
        if show_evidence:
            # 先用声明字段执行受保护读取和审计，再按前面已通过的字段投影每条明细。
            result.pop("evidence")
            result["sections"] = [{"title": title, "rows": rows} for title, rows in (
                ("项目与经营依据", self.project_evidence()), ("结算依据", self.settlement_evidence()),
                ("截至月末的应收与核销依据", self.receivable_evidence())) if rows]
        return result


class ProjectIncomeLedger(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    def get(self, request, pk=None):
        detail = pk is not None
        if "period_month" in request.query_params:
            self.policy.require_query_fields(RESOURCE, "view", ("period_month",))
        month = report_month(request)
        rows = self.policy.scope(RESOURCE, "view").filter(month_versions(month)).order_by("project_id")
        if detail:
            validate_query(request, ("period_month",))
            version = rows.filter(project_id=pk).first()
            if version is None:
                raise PolicyDenied()
            versions = [version]
        else:
            pager = APIPagination()
            pager.allowed_query_params = (*pager.allowed_query_params, "period_month")
            versions = pager.paginate_queryset(rows, request)
        projects = get_project_sources(versions, month, detail=detail)
        settlements, debts, movements = finance_sources(list(projects), month, detail=detail)

        @lru_cache(maxsize=None)
        def source_states(code, department_id):
            try:
                return self.policy.read_fields(code, "view", Ownership(department_id=department_id))
            except PolicyDenied:
                return {}

        result = [IncomeRow(self.policy, source_states, version, month, projects[version.project_id],
                            settlements[version.project_id], debts[version.project_id], movements).present(detail)
                  for version in versions]
        return Response(result[0]) if detail else pager.get_paginated_response(result)
