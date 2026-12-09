"""从经营月报冻结版本拆解成本，按月结、实付份额和公司承担逐行对账。"""

from collections import defaultdict
from functools import lru_cache

from django.core.exceptions import ValidationError

from apps.pm.models import MonthResult, Project
from apps.pm.month_result_models import MonthResultSource
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money
from ..company_reports import authorize as authorize_company
from ..models import ManualExpense, Reimbursement, ReimbursementPaymentLine
from .company_month_sources import COMPONENTS
from .company_reports import BASE_ITEM, REPORT_ITEMS
from .monthly_expense_report import CASH_FIELDS, MANUAL, MANUAL_FIELDS, REIM
from .project_labor import REPORT


BASE_FIELDS = {
    REPORT: ("period_month", "project_name", "revision_no", "labor_cost"),
    "pm.month_result": (
        "period_month",
        "project_id",
        "revision_no",
        "business_cost",
        "labor_cost",
        "management_cost",
        "sales_expense",
        "requires_source_review",
    ),
    "pm.project": ("name",),
}
BUCKETS = ("labor", "direct", "shared", "company", "pending")
EXTRA_ITEMS = {"FINANCIAL_INTEREST", "HANDLING_FEE", "TAX_SURCHARGE", "NON_OPERATING"}


class CostAccess:
    """一次读事务内取授权。项目当前归属、月结原部门及凭据来源各自检查。"""

    def __init__(self, policy, department, name):
        self.policy = policy
        self.department = department
        self.name = name.casefold()
        self.menus = {m["code"] for m in policy.menus()}
        self.plain = lru_cache(maxsize=None)(self._plain)
        allowed = None
        for resource in BASE_FIELDS:
            policy.require_action(resource, "view")
            departments = set(policy.departments_with_access(resource, "view").values_list("pk", flat=True))
            allowed = departments if allowed is None else allowed & departments
        self.allowed = allowed
        self.dept_names = dict(
            policy.departments_with_access("pm.project", "view", plain_fields=("department_id",))
            .filter(pk__in=allowed)
            .values_list("pk", "name")
        )
        if department and department not in self.dept_names:
            raise PolicyDenied("scope")
        if name:
            policy.require_query_fields(REPORT, "view", ("project_name",))
            policy.require_query_fields("pm.project", "view", ("name",))
        self.company = False
        if not department and not name:
            try:
                authorize_company(policy)
                for resource, fields in BASE_FIELDS.items():
                    self.plain(resource, None, fields)
                self.company = True
            except PolicyDenied:
                pass

    def _plain(self, resource, department, fields):
        states = self.policy.read_fields(resource, "view", Ownership(department_id=department))
        if any(states.get(field) != "PLAIN" for field in fields):
            raise PolicyDenied("field")

    def visible(self, current, frozen):
        if current not in self.allowed or (
            frozen not in self.allowed and not (self.company and frozen is None)
        ):
            return False
        for dept in {current, frozen}:
            for code, fields in BASE_FIELDS.items():
                self.plain(code, dept, fields)
        return True

    def link(self, code, path, **query):
        if code in self.menus:
            return {"path": path, "query": query}
        return None


class FrozenCosts:
    """先保留月结的成本总额，再把已计入的原单从原科目移到对应明细；同一份额始终只出现一次。"""

    def __init__(self, record, access):
        self.access = access
        self.record = record
        self.source = record.snapshot
        self.month = self.source["period_month"]
        self.lines = []
        self.projects = {}
        self.departments = set()
        self.partial = False
        close_ids = [p["close_id"] for p in self.source["projects"] if p["close_id"]]
        self.closes = MonthResult.objects.select_related("project_version").in_bulk(close_ids)
        self.close_parts = {}
        for part in MonthResultSource.objects.filter(
            result_id__in=close_ids, expense_input__isnull=False, used_amount__isnull=False
        ):
            # 与原经营月报的 adopted 判定完全一致。不完整月结里该科目尚无金额，
            # 即使列过候选费用，也不能把这笔原单认作已经计入月结。
            if getattr(self.closes[part.result_id], COMPONENTS[part.component_code]) is not None:
                self.close_parts[part.result_id, part.expense_input_id, part.expense_allocation_id] = part
        current = dict(
            Project.objects.filter(pk__in=[p["project_id"] for p in self.source["projects"]]).values_list(
                "pk", "department_id"
            )
        )
        self.visible_project_ids = set()
        self.project_departments = {}
        self.remainders = {}
        self.adopted = set()
        for project in self.source["projects"]:
            pk = project["project_id"]
            close = self.closes.get(project["close_id"])
            frozen = project.get("department_id", close.project_version.department_id if close else None)
            if not access.visible(current.get(pk), frozen):
                continue
            # 还需覆盖月结冻结部门；月报中该月项目版本可能已经更正。
            if close and close.project_version.department_id != frozen:
                if close.project_version.department_id not in access.allowed:
                    continue
                for code, fields in BASE_FIELDS.items():
                    access.plain(code, close.project_version.department_id, fields)
            self.visible_project_ids.add(pk)
            if frozen is not None:
                self.departments.add(frozen)
            if (
                access.department
                and frozen != access.department
                or access.name not in project["name"].casefold()
            ):
                continue
            self.projects[pk] = project
            self.project_departments[pk] = {current[pk], frozen}
            if close:
                self.project_departments[pk].add(close.project_version.department_id)
            self.partial |= bool(project["issues"])
            if close:
                for field in BASE_ITEM:
                    amount = getattr(close, field)
                    if amount is not None:
                        self.remainders[pk, field] = amount
        self._expenses()
        self._remaining_costs()
        if access.company:
            self._pending_labor()
            for line in self.source["labor"]:
                self.add(
                    None,
                    "company",
                    "LABOR_COST",
                    line["amount"],
                    "company_labor",
                    line["batch_id"],
                    None,
                    f"{self.month} 公司承担人工 · 批次编号 {line['batch_id']}",
                    access.link(
                        "finance.company_report.menu.list",
                        "/finance/company-reports",
                        period_month=self.month,
                        revision=record.revision_no,
                    ),
                )

    def add(self, pk, bucket, item, amount, kind, source_id, version, label, link):
        self.lines.append(
            {
                "month": self.month,
                "revision": self.record.revision_no,
                "project_id": pk,
                "project_name": self.projects[pk]["name"] if pk else None,
                "bucket": bucket,
                "item": item or "UNMAPPED",
                "amount": money.fmt(amount) if amount is not None else None,
                "source_kind": kind,
                "source_id": source_id,
                "source_revision": version,
                "label": label,
                "link": link,
            }
        )

    def _pending_labor(self):
        """待归属人工仅计确切分额。老月报没有冻结金额时显示其原始原因。"""
        frozen = self.source.get("_pending_labor")
        if frozen is None:
            frozen = {
                "batches": [],
                "unknown": [
                    reason
                    for reason in self.source["issues"]
                    if "人工分摊" in reason or "尚未确认分摊的人员成本" in reason
                ],
            }
        link = self.access.link(
            "finance.company_report.menu.list",
            "/finance/company-reports",
            period_month=self.month,
            revision=self.record.revision_no,
        )
        for batch in frozen["batches"]:
            self.add(
                None,
                "pending",
                "LABOR_COST",
                batch["amount"],
                "pending_labor",
                batch["batch_id"],
                None,
                f"待归属人工 · 批次编号 {batch['batch_id']}",
                link,
            )
        for reason in frozen["unknown"]:
            self.add(
                None,
                "pending",
                "LABOR_COST",
                None,
                "pending_labor",
                self.record.pk,
                self.record.revision_no,
                reason,
                link,
            )

    def _expenses(self):
        entries = self.source["expenses"]
        # 老月报没有冻结经办部门、版次和归属类型，按冻结来源主键读取对应原版，不能读后续更正版。
        manuals = ManualExpense.objects.in_bulk([e["id"] for e in entries if e["kind"] == "manual"])
        payments = ReimbursementPaymentLine.objects.select_related("approval").in_bulk(
            [e["id"] for e in entries if e["kind"] == "reimbursement"]
        )
        claims = dict(
            Reimbursement.objects.filter(
                pk__in=[p.approval.object_id for p in payments.values()]
            ).values_list("pk", "department_id")
        )
        for e in entries:
            selected = [
                s
                for s in e["shares"]
                if s["project_id"] in self.projects
                or (self.access.company and s["bearer"] in ("company", "pending"))
            ]
            pending_whole = not e["shares"] and bool(e["issues"]) and self.access.company
            if not selected and not pending_whole:
                continue
            manual = e["kind"] == "manual"
            original = manuals.get(e["id"]) if manual else payments.get(e["id"])
            if original is None:
                raise PolicyDenied("scope")
            owner = original.department_id if manual else original.approval.snapshot.get("department_id")
            fields = (
                (*MANUAL_FIELDS, "rent_rooms")
                if manual
                else (*CASH_FIELDS, "share_amount", "expense_allocation_id")
            )
            resource = MANUAL if manual else REIM
            source_departments = {owner, e.get("department_id", owner)}
            if not manual:
                source_departments.add(claims.get(original.approval.object_id))
            for share in selected:
                source_departments.update(self.project_departments.get(share["project_id"], ()))
            for dept in source_departments:
                self.access.plain(resource, dept, fields)
            source_version = e.get("source_revision", original.revision_no if manual else None)
            link = self.access.link(
                resource + ".menu.list",
                "/finance/manual-expenses" if manual else "/finance/reimbursements",
                view_expense=e["original_id"],
            )
            # 多项目原单涉及不在本次账号范围内的项目时，只提供本项目份额和月结原单。
            if any(s["project_id"] and s["project_id"] not in self.visible_project_ids for s in e["shares"]):
                link = None
            label = f"{e['voucher']} · 第 {e['line']} 行"
            if pending_whole:
                self.add(
                    None, "pending", e["item"], e["amount"], e["kind"], e["id"], source_version, label, link
                )
            for s in selected:
                pk = s["project_id"]
                close_id = self.projects[pk]["close_id"] if pk else None
                part = self.close_parts.get((close_id, e["project_cost_id"], e["allocation_id"]))
                # 旧版没有 included。一项普通项目费用须由当年月结实际采用，额外税费可独立计入。
                included = s.get("included")
                if included is None:
                    included = s["bearer"] == "company" or (
                        s["bearer"] == "project"
                        and (
                            s["adopted_in_close"]
                            or (not part and (not e["project_cost_id"] or e["item"] in EXTRA_ITEMS))
                        )
                    )
                if not included:
                    if pk in self.projects:
                        self.partial = True
                    if self.access.company:
                        self.add(
                            pk,
                            "pending",
                            e["item"],
                            s["amount"],
                            e["kind"],
                            e["id"],
                            source_version,
                            label,
                            link,
                        )
                    continue
                if s["adopted_in_close"]:
                    if part is None or (pk, COMPONENTS[part.component_code]) not in self.remainders:
                        raise ValidationError("月报采用的费用来源与冻结项目月结不一致，请核对所选版本。")
                    self.remainders[pk, COMPONENTS[part.component_code]] -= money.d(s["amount"])
                    self.adopted.add(part.pk)
                if pk:
                    shared = (
                        e["allocation_id"]
                        or e.get("bearer") in ("SHARED", "ROOMS")
                        or (manual and original.bearer_code == "ROOMS")
                    )
                    bucket = "shared" if shared else "direct"
                else:
                    bucket = "company"
                self.add(pk, bucket, e["item"], s["amount"], e["kind"], e["id"], source_version, label, link)

    def _remaining_costs(self):
        for part in self.close_parts.values():
            if not part.expense_allocation_id or part.pk in self.adopted:
                continue
            close = self.closes[part.result_id]
            pk = close.project_id
            field = COMPONENTS[part.component_code]
            if (pk, field) in self.remainders:
                self.remainders[pk, field] -= part.used_amount
                self.close_line(pk, "shared", BASE_ITEM[field], part.used_amount)
        for (pk, field), amount in self.remainders.items():
            if amount:
                self.close_line(pk, "labor" if field == "labor_cost" else "direct", BASE_ITEM[field], amount)

    def close_line(self, pk, bucket, item, amount):
        project = self.projects[pk]
        link = self.access.link(
            "pm.month_result.menu.manage", "/pm/month-results", view_month_result=project["close_id"]
        )
        self.add(
            pk,
            bucket,
            item,
            amount,
            "month_result",
            project["close_id"],
            project["revision"],
            f"{project['name']} · {self.month} 月结 · 第 {project['revision']} 版",
            link,
        )

    def benchmark(self):
        if self.access.company:
            known = self.source["summary"]["known_cost"]
            return money.d(known) if known is not None else None
        if not any(
            p["close_cost"] is not None or money.d(p["additional_cost"]) for p in self.projects.values()
        ):
            return None
        return sum(
            (money.d(p["close_cost"] or "0") + money.d(p["additional_cost"]) for p in self.projects.values()),
            money.ZERO,
        )


def figures(lines, benchmark, company, missing=False):
    """待归属款另列。没有有效成本来源时保留空值，以便区别已确认零成本。"""
    sums = defaultdict(lambda: money.ZERO)
    known_pending = False
    complete = not missing
    for line in lines:
        if line["amount"] is None:
            complete = False
        else:
            sums[line["bucket"]] += money.d(line["amount"])
            if line["bucket"] == "pending":
                known_pending = True
    booked = sum((sums[k] for k in BUCKETS if k != "pending"), money.ZERO)
    values = {
        k: money.fmt(sums[k])
        if (company or k not in ("company", "pending"))
        and (benchmark is not None or k == "pending" and bool(lines))
        else None
        for k in BUCKETS
    }
    if not complete and not known_pending:
        values["pending"] = None
    return {
        **values,
        "pending_complete": complete if company else None,
        "total": money.fmt(booked) if benchmark is not None else None,
        "benchmark": money.fmt(benchmark) if benchmark is not None else None,
        "difference": money.fmt(booked - benchmark) if benchmark is not None else None,
    }


def summarize(months, records, access):
    """同一期间各月份分别采用冻结版本；分页仅裁剪结果与钻取原单。"""
    trend, lines, projects, departments = [], [], {}, set()
    by_project = defaultdict(list)
    project_benchmarks = {}
    comparisons = []
    for month in months:
        record = records.get(month)
        data = FrozenCosts(record, access) if record else None
        benchmark = data.benchmark() if data else None
        if benchmark is not None:
            comparisons.append(benchmark)
        monthly = data.lines if data else []
        if data:
            lines.extend(monthly)
            projects.update(data.projects)
            departments.update(data.departments)
            for pk, project in data.projects.items():
                if project["close_cost"] is not None or money.d(project["additional_cost"]):
                    project_benchmarks[pk] = (
                        project_benchmarks.get(pk, money.ZERO)
                        + money.d(project["close_cost"] or "0")
                        + money.d(project["additional_cost"])
                    )
            for line in monthly:
                by_project[line["project_id"]].append(line)
        status = (
            "MISSING"
            if not record
            else record.snapshot["status"]
            if access.company
            else ("PENDING" if data.partial or benchmark is None else "READY")
        )
        trend.append(
            {
                "month": month.strftime("%Y-%m"),
                "revision": record.revision_no if record else None,
                "status": status,
                **figures(monthly, benchmark, access.company, missing=record is None),
            }
        )
    totals = figures(
        lines,
        sum(comparisons, money.ZERO) if comparisons else None,
        access.company,
        missing=len(records) != len(months),
    )
    items = defaultdict(lambda: money.ZERO)
    for line in lines:
        if line["bucket"] != "pending":
            items[line["item"]] += money.d(line["amount"])
    result = []
    for pk, project in sorted(projects.items()):
        rows = by_project[pk]
        costs = figures(rows, project_benchmarks.get(pk), False)
        result.append(
            {
                "project_id": pk,
                "project_name": project["name"],
                **{key: costs[key] for key in ("labor", "direct", "shared", "total")},
            }
        )
    return {
        "totals": totals,
        "trend": trend,
        "company_visible": access.company,
        "departments": [
            {"id": pk, "name": access.dept_names[pk]} for pk in sorted(departments & access.dept_names.keys())
        ],
        "items": [
            {"code": key, "label": REPORT_ITEMS[key][1], "amount": money.fmt(v)} for key, v in items.items()
        ],
        "results": result,
    }, lines
