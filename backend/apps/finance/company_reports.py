"""公司经营月报版本查询和重新出表，逐次核对全公司范围及来源金额权限。"""
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.services.operations import _required_text
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .expense_mappings import month, read_access
from .models import CompanyOperatingReport
from .services.company_reports import archive, previous_month, report_payload
from .services.monthly_expense_report import CASH_FIELDS, MANUAL, MANUAL_FIELDS, REIM
from .workbench import _data


RESOURCE = "finance.company_report"
WRITE = ("period_month","reason")
SOURCE_FIELDS = {RESOURCE:("period_month","revision_no","summary","sources","reason"),
    MANUAL:(*MANUAL_FIELDS,"rent_rooms"), REIM:(*CASH_FIELDS,"share_amount","expense_allocation_id"),
    "finance.income":("project_id","settlement_amount","settled_at","revision_no"),
    "pm.project":("name",),"pm.labor_share":("allocated_amount","allocation_batch_id","needs_review"),
    "hr.employee_cost":("status_code","revision_no"),
    "pm.month_result":("project_id","revision_no","requires_source_review","selected_income_amount",
                       "business_cost","management_cost","sales_expense","labor_cost")}


def authorize(policy):
    """归档是一整份公司报表，部门级权限无法从合计反推出其他部门的金额。"""
    read_access(policy)
    for resource,fields in SOURCE_FIELDS.items():
        states = policy.read_fields(resource,"view",Ownership())
        if any(states.get(field)!="PLAIN" for field in fields):
            raise PolicyDenied("field")


class CompanyReports(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view","post":"create"}

    @projected_list
    def get(self,request):
        validate_query(request,("period_month","revision"))
        authorize(self.policy)
        selected = request.query_params.get("period_month")
        latest_month = previous_month(timezone.localdate())
        period = month(selected) if selected is not None else latest_month
        if period>latest_month:
            raise ValidationError("请选择已经结束的经营月份。")
        rows = CompanyOperatingReport.objects.filter(period_month=period).order_by("-revision_no")
        history = list(rows.values("revision_no","created_at","reason"))
        revision = request.query_params.get("revision")
        if revision is not None:
            if not revision.isascii() or not revision.isdecimal() or not 1<=len(revision)<=8:
                raise ValidationError("月报版本无效。")
            row = rows.filter(revision_no=int(revision)).first()
            if not row:
                raise ValidationError("未找到所选经营月份的该版月报。")
        else:
            row = rows.first()
        caps = self.policy.create_capabilities(RESOURCE,WRITE)
        report = None
        if row:
            summary = row.snapshot["summary"]
            report = {**report_payload(row.snapshot), "summary": {**summary, "final_profit": summary["profit_after_non_operating"]}}
        response = Response({"period_month":period.isoformat()[:7],"history":history,
            "revision":row.revision_no if row else None,"report":report,
            "can_generate":caps["can_create"] and set(WRITE)<=set(caps["create_fields"])})
        record_read(actor=request.user,resource=RESOURCE,action="company_report")
        response["Cache-Control"] = "private, no-store"
        return response

    @report_snapshot()
    def post(self,request):
        validate_query(request)
        data = _data(request,(*WRITE,"expected_revision"))
        reason = _required_text(data["reason"],"reason",255)
        version = data["expected_revision"]
        if type(version) is not int or version<0:
            raise ValidationError("请先查询本月已有版本。")

        def check():
            policy = for_user(request.user)
            authorize(policy)
            target = policy.require_create(RESOURCE,{"ownership":Ownership()})
            policy.require_write_fields(RESOURCE,"create",target,WRITE)

        row,changed = archive(month(data["period_month"]),actor=request.user,reason=reason,expected=version,authorize=check)
        if changed:
            record_change(actor=request.user,resource=RESOURCE,action="policy.write",target=row)
        return Response({"revision":row.revision_no,"created":changed})
