"""只从核算记录的实际外键打开来源。原单与父单分别经过记录和字段授权。"""
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.business import related
from apps.rbac.services.policy import PolicyDenied
from .models import PayrollAdjustment
from .services.manual_adjustments import payroll_sources, result_department
from .social_bill_access import employee_month_segments, require_segment_access


def project_source(policy, resource, row, fields, loaders=None):
    policy.require_object(resource, "view", row)
    return policy.project(resource, "view", row, fields, plain_loaders=loaders)


def doc(label, values):
    return {"label": label, "fields": {k: v for k, v in values.items() if v not in (None, "")}}


def social_doc(policy, bill):
    if bill is None:
        return []
    jobs = list(employee_month_segments(bill.employee_id, bill.period_month))
    if not jobs:
        return []
    require_segment_access(policy, jobs, "view")
    return [doc("社保账单", {"period_month": bill.period_month, "revision_no": bill.revision_no,
                         "source_reference": bill.source_reference})]


def cost_documents(policy, cost, field):
    if field in ("payroll_record_ids", "payroll_versions"):
        result = []
        from .payroll_models import PayrollRecord
        records = PayrollRecord.objects.filter(pk__in=cost.lines.values("payroll_record_id"),
            employee_id=cost.employee_id).select_related("batch")
        for row in policy.scope("hr.payroll_run", "view").filter(records).order_by("pk"):
            values = project_source(policy, "hr.payroll_run", row, {"batch_code": row.batch.batch_code,
                "period_month": row.batch.period_month, "batch_revision": row.batch.revision_no,
                "employee_name": row.employee_name_snapshot})
            if values:
                result.append(doc("工资核算", values))
        return result
    if field in ("social_input_id", "social_versions"):
        from .models import SocialInput
        records = SocialInput.objects.filter(pk__in=cost.lines.values("social_input_id"),
            employee_id=cost.employee_id, period_month=cost.period_month)
        return [item for bill in records for item in social_doc(policy, bill)]
    return []


def payroll_documents(policy, row, field):
    if field == "attendance_id" and row.attendance_month_id:
        a = row.attendance_month
        if (a.employee_id != row.employee_id or a.period_month != row.batch.period_month
                or a.employment_id not in (None, row.employment_id)):
            return []
        keys = ("period_month", "revision_no", "unit_code", "required_units", "credited_units", "source_reference")
        data = project_source(policy, "hr.attendance_month", a, {key: getattr(a, key) for key in keys})
        return [doc("月度出勤", data)] if data else []
    if field == "social_input_id":
        from .services.payroll_processing import latest_social
        bill = row.social_input if row.social_input_id else latest_social(row)
        result = social_doc(policy, bill)
        if result and not row.social_input_id:
            result[0]["label"] += "（待采用）"
        return result
    if field == "wage_sources":
        from .wage_api import check_access, visible
        from .workbench_actions import payroll_roster_assignment
        current = payroll_roster_assignment(policy, row)
        check_access(policy, row.assignment, "view")
        check_access(policy, current, "view")
        wages = visible(policy, current).filter(pk__in=row.lines.values("wage_standard_id")).order_by("valid_from", "pk")
        return [doc("工资标准", {"revision_no": w.version_no, "valid_from": w.valid_from,
                             "valid_to": w.valid_to, "source_reference": w.source_reference}) for w in wages]
    if field == "adjustment_ids":
        items = payroll_sources(policy, row, list(row.lines.order_by("line_no")))
        result = [doc("绩效调整", {k: v for k, v in item.items() if k in
                ("period_month", "business_month", "result_kind", "result_version", "reason", "amount")}) for item in items]
        from .wage_entry_api import RESOURCE, projected
        from .services.wage_entries import rows as wage_entries
        try:
            entries = policy.scope(RESOURCE, "view").filter(wage_entries().filter(
                employment_id=row.employment_id, pk__in=row.lines.values("adjustment_id")))
            for entry in entries:
                fields = projected(policy, entry)
                result.append(doc("工资奖扣", {k: v for k, v in fields.items() if k in
                    ("period_month","revision_no","reason","source_record_key","entry_amount")}))
        except PolicyDenied:
            pass
        return result
    if field == "performance_ids":
        from .performance_result_models import PerformanceItem
        items = PerformanceItem.objects.filter(pk__in=row.lines.values("performance_item_id"),
                                               employment_id=row.employment_id).select_related("employment")
        result = []
        for item in items:
            target = PayrollAdjustment(manual_result=item, employment_id=item.employment_id,
                                       manual_department_id=result_department(item))
            try:
                values = project_source(policy, "hr.performance_adjustment", target,
                    {"business_month": item.period_month, "result_version": item.revision_no,
                     "result_kind": item.get_category_code_display()})
            except PolicyDenied:
                continue
            if values:
                result.append(doc("绩效结果", values))
        return result
    if field == "tax_input_id":
        from .services.payroll_processing import latest_tax
        tax = row.adopted_tax if row.confirmed_at else (latest_tax(row) if row.gross_confirmed_at else None)
        if tax and tax.payroll_record_id == row.pk:
            from .services.payroll import tax_feedback_amount
            data = policy.project("hr.payroll_run", "view", row, {"period_month": row.batch.period_month, "tax_amount": True},
                                  plain_loaders={"tax_amount": lambda _: tax_feedback_amount(tax)})
            return [doc("税额反馈" if row.confirmed_at else "税额反馈（待采用）", {**data, "revision_no": tax.revision_no})]
    return []


class SourceDocuments:
    action_map = {"get": "view"}
    source_fields = ()

    @report_snapshot()
    def get(self, request, pk, field):
        validate_query(request)
        if field not in self.source_fields:
            raise PolicyDenied("field")
        row = related(self.policy, self.resource_code, self.queryset(), pk=pk)
        if self.policy.read_fields(self.resource_code, "view", row).get(field) != "PLAIN":
            raise PolicyDenied("field")
        try:
            documents = self.documents(self.policy, row, field)
        except PolicyDenied:
            documents = []
        record_read(actor=request.user, resource=self.resource_code, action="view", target=pk)
        return Response({"documents": documents}, headers={"Cache-Control": "private, no-store"})
