"""正式开票台账入口。列表、签认、原件访问分别使用本次请求的单据及字段授权。"""
from apps.rbac.api.business import projected_list
from apps.pm.business_identity import business_context
from hashlib import sha256
from urllib.parse import unquote
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Subquery
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from rest_framework.response import Response
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.api.files import FileSessionAuthentication
from apps.infra.services.authorization_audit import record_change, record_read
from apps.infra.services.private_files import filename, validate_content
from apps.pm.models import Project
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id
from apps.rbac.api.row_commands import command_projection
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .invoice_declaration import HEAD, EDIT, AMEND, TITLES, EXCEPTION_REQUIRED, EXCEPTION_OPTIONAL
from .invoice_models import Invoice, InvoiceOriginal
from . import invoice_source_access as sources
from .services import invoices
from .services.invoice_progress import INVOICE_FIELDS, invoice_progress

RESOURCE = "finance.invoice"
SPECS = {"update":((),EDIT),"confirm":((),()),"void":((),()),"revise":(("correction_reason",),tuple(k for k in AMEND if k!="correction_reason"))}
SPECS.update({cmd: (EXCEPTION_REQUIRED, EXCEPTION_OPTIONAL) for cmd in ("credit", "reissue")})
SPECS["replace"] = ((*EXCEPTION_REQUIRED, "cancellation_on"), EXCEPTION_OPTIONAL)


def scoped(context):
    source=InvoiceOriginal.objects.filter(invoice_id=OuterRef("pk"))
    root = Invoice.objects.filter(invoice_key=OuterRef("invoice_key"), revision_no=1)
    return context.scope(RESOURCE,"view").filter(Invoice.objects.select_related("project","settlement_feedback__project")).annotate(
        has_original=Exists(source),original_name=Subquery(source.values("filename")[:1]),
        first_confirmation=Subquery(root.values("confirmed_at")[:1]))


def row_output(context,row):
    deadline = invoices.correction_deadline(row)
    derived = {"original_file", "correction_deadline", *sources.LINK_FIELDS, "settlement_revision_no",
               "initial_adjustment_reason", "remaining_invoice_amount"}
    values={k:getattr(row,k) for k in TITLES if k not in derived}
    values.update(sources.source_evidence(context,row))
    values.update(correction_deadline=deadline, exception_kind=row.get_exception_kind_display() or "普通开票")
    values.update(id=row.pk,original_file="已归档" if row.has_original else "待归档")
    data=context.project(RESOURCE,"view",row,values)
    specs={**SPECS,"update":((),AMEND if row.supersedes_id else EDIT)}
    if row.exception_origin_id and not row.supersedes_id:
        specs["update"] = ((), tuple(k for k in (*EXCEPTION_REQUIRED, *EXCEPTION_OPTIONAL) if k != "exception_voucher"))
    if data.get("status_code") in ("CONFIRMED","DRAFT","VOID"):
        data.update(command_projection(context,RESOURCE,row,specs,available=lambda cmd: invoices.command_available(row, cmd, deadline)))
        if row.settlement_feedback_id and not row.supersedes_id and row.status_code == "DRAFT":
            try:
                sources.require_source_fields(context,Ownership(department_id=row.project.department_id),row.settlement_feedback)
            except PolicyDenied:
                for cmd in ("update","confirm"):
                    if cmd in data["actions"]:
                        data["actions"].remove(cmd)
                    data["action_fields"].pop(cmd,None)
    else:
        data.update(actions=[],action_fields={})
    if data.get("status_code")=="CONFIRMED" and data.get("original_file") in ("已归档","待归档"):
        try:
            if row.has_original:
                context.require_object(RESOURCE,"download",row)
                if context.read_fields(RESOURCE,"download",row).get("original_file")=="PLAIN":
                    data["actions"].append("print_original")
            else:
                context.require_write_fields(RESOURCE,"attach_original",row,["original_file"])
                data["actions"].append("attach_original")
        except PolicyDenied:
            pass
    if any(action in SPECS for action in data["actions"]):
        data["action_version"]=row.action_version
    return data


class InvoiceRows(ResourceAPIView):
    resource_code=RESOURCE
    action_map={"get":"view","post":"create"}

    @projected_list
    @business_context
    def get(self,request,pk=None):
        rows=scoped(self.policy).order_by("-pk")
        if pk is not None:
            validate_query(request)
            row=rows.filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            return Response(row_output(self.policy,row))
        pager=APIPagination()
        selected=pager.paginate_queryset(rows,request)
        response=pager.get_paginated_response([row_output(self.policy,r) for r in selected])
        response.data["capabilities"]=self.policy.create_capabilities(RESOURCE,HEAD)
        # 依据来自独立授权的月收入台账，允许无台账菜单但有读取权限的开票经办人核对。
        try:
            self.policy.require_query_fields("finance.project_income", "view", ("period_month",))
            response.data["capabilities"]["can_view_project_basis"] = True
        except PolicyDenied:
            response.data["capabilities"]["can_view_project_basis"] = False
        return response

    def post(self,request):
        validate_query(request)
        if not isinstance(request.data,dict):
            raise ValidationError("开票字段有误。")
        values=dict(request.data)
        key=values.pop("request_key",None)
        if type(values.get("project_id")) is not int:
            raise ValidationError("需要选择项目。")
        with control_transaction():
            context=for_user(request.user)
            project=Project.objects.select_for_update().select_related("client").filter(pk=values["project_id"]).first()
            if project is None:
                raise PolicyDenied()
            owner=context.require_create(RESOURCE,{"department_id":project.department_id})
            context.require_write_fields(RESOURCE,"create",owner,values.keys())
            if values.get("settlement_feedback_id") is not None:
                sources.require_selected_source(context,project,values["settlement_feedback_id"])
            row=invoices.draft(project,values,context.current_user(),key)
            record_change(actor=request.user,action="policy.write",target=row,resource=RESOURCE+".action.create")
        return Response(status=204)


class InvoiceCommand(ResourceAPIView):
    resource_code=RESOURCE

    def post(self,request,pk):
        validate_query(request)
        if not isinstance(request.data,dict):
            raise ValidationError("操作无效。")
        values=dict(request.data)
        key,version=values.pop("request_key",None),values.pop("action_version",None)
        required,optional=SPECS[self.action]
        if values.keys()-set((*required,*optional)) or set(required)-values.keys():
            raise ValidationError("操作字段有误。")
        with control_transaction():
            context=for_user(request.user)
            row=context.scope(RESOURCE,"view").filter(Invoice.objects.select_for_update()).filter(pk=pk).first()
            if row is None:
                raise PolicyDenied()
            context.require_object(RESOURCE,self.action,row)
            if values:
                context.require_write_fields(RESOURCE,self.action,row,values.keys())
            project=Project.objects.select_for_update().get(pk=row.project_id)
            if row.settlement_feedback_id and not row.supersedes_id and self.action in ("update","confirm"):
                sources.require_selected_source(context,project,row.settlement_feedback_id)
            invoices.apply_command(row,self.action,values,context.current_user(),key,version)
            record_change(actor=request.user,action="policy.write",target=row,resource=RESOURCE+".action."+self.action)
        return Response(status=204)


class InvoiceSettlementOptions(ResourceAPIView):
    """按选定项目和业务月列出可用结算，返回金额使用原单实际结款的精度。"""
    resource_code = RESOURCE
    action_map = {"get": "create"}

    @projected_list
    def get(self, request):
        from .income_workbench import report_month
        params = request.query_params
        for key in ("project_id", "settlement_feedback_id"):
            if key in params and (not params[key].isascii() or not params[key].isdigit() or len(params[key]) > 19):
                raise ValidationError("来源查询编号无效。")
        if "project_id" not in params or "period_month" not in params:
            raise ValidationError("请选择项目和业务月。")
        project = Project.objects.filter(pk=positive_id(int(params["project_id"]))).first()
        if project is None:
            raise PolicyDenied()
        target, current_fields = sources.require_start(self.policy,project)
        rows = self.policy.scope(sources.INCOME,"view").filter(SettlementFeedback.objects.all())
        rows = invoices.invoice_settlement_sources(rows).filter(project=project, business_period_month=report_month(request))
        if "settlement_feedback_id" in params:
            rows = rows.filter(pk=positive_id(int(params["settlement_feedback_id"])))
        # 一个项目同月可以有两个原单归属。先按每个原单部门核对权限，再计算分页总数。
        fields_by_dept = {None:current_fields, project.department_id:current_fields}
        def permitted(department_id):
            if department_id not in fields_by_dept:
                try:
                    _, fields_by_dept[department_id] = sources.require_source_fields(
                        self.policy, Ownership(department_id=project.department_id), Ownership(department_id=department_id))
                except PolicyDenied:
                    fields_by_dept[department_id] = {}
            return bool(fields_by_dept[department_id])
        for department_id in rows.order_by().values_list("confirmed_department_id",flat=True).distinct():
            if not permitted(department_id):
                rows = rows.exclude(confirmed_department_id=department_id)
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params,"project_id","period_month","settlement_feedback_id")
        page = pager.paginate_queryset(rows.order_by("financial_record_key","pk"),request)
        options = []
        progress = None
        if page and all(target.get(field) == "PLAIN" for field in (*INVOICE_FIELDS, "remaining_invoice_amount")):
            progress = invoice_progress([project.pk], report_month(request))[project.pk]
        for row in page:
            source = fields_by_dept[row.confirmed_department_id]
            option = {"id": row.pk, "settlement_no": row.financial_record_key,
                      "business_period_month":row.business_period_month, "suggested_gross_amount":format(row.settlement_amount,"f")}
            if target["settlement_revision_no"] == source["revision_no"] == "PLAIN":
                option["revision_no"] = row.revision_no
            if target["settlement_period_month"] == source["settlement_period_month"] == "PLAIN":
                option["settlement_period_month"] = row.settlement_period_month
            line = progress.settlements.get(row.feedback_key) if progress and not progress.unresolved else None
            # 原票可能采用过历史部门的结算版。每个来源部门在本次请求中只核验一次。
            if line and line.status != "待核对" and all(permitted(doc.settlement_feedback.confirmed_department_id)
                    for doc, _ in line.entries if doc.settlement_feedback_id):
                option["remaining_invoice_amount"] = format(line.remaining, ".2f")
            options.append(option)
        return pager.get_paginated_response(options)


class Original(ResourceAPIView):
    """按单据版本取原件。禁止用任意文件编号获取内容，下载审计提交后才输出。"""
    resource_code=RESOURCE
    authentication_classes=[FileSessionAuthentication]
    action_map={"get":"download","post":"attach_original"}

    def invoice(self,context,pk):
        query=context.scope(RESOURCE,"view").filter(Invoice.objects.select_for_update())
        row=query.filter(pk=pk,status_code="CONFIRMED").first()
        if row is None:
            raise PolicyDenied()
        context.require_object(RESOURCE,self.action,row)
        if context.read_fields(RESOURCE,"view",row).get("original_file")!="PLAIN":
            raise PolicyDenied()
        return row

    def post(self,request,pk):
        validate_query(request)
        try:
            length=int(request.META.get("CONTENT_LENGTH",""))
        except (TypeError,ValueError) as exc:
            raise ValidationError("缺少文件长度。") from exc
        if not 0 < length <= settings.MBOSS_FILE_MAX_BYTES:
            return Response(status=413)
        name=filename(unquote(request.headers.get("X-File-Name","")))
        if name.rsplit(".",1)[-1].lower() not in {"pdf","png","jpeg","jpg"}:
            raise ValidationError("只支持 PDF 或图片原件。")
        content=request._request.read(length+1)
        if len(content)!=length:
            raise ValidationError("原件长度不一致。")
        media=validate_content(name,content)
        digest=sha256(content).hexdigest()
        with control_transaction():
            ctx=for_user(request.user)
            row=self.invoice(ctx,pk)
            ctx.require_write_fields(RESOURCE,self.action,row,["original_file"])
            archived=InvoiceOriginal.objects.filter(invoice=row).values("sha256").first()
            if archived and archived["sha256"]!=digest:
                raise ValidationError("该版本已有原件。")
            if not archived:
                InvoiceOriginal.objects.create(invoice=row,filename=name,media_type=media,sha256=digest,
                                               content=content,uploaded_by=request.user)
                record_change(actor=request.user,action="policy.write",target=row,resource=RESOURCE+".action.attach_original")
        return Response(status=204)

    def get(self,request,pk):
        validate_query(request)
        with control_transaction():
            ctx=for_user(request.user)
            row=self.invoice(ctx,pk)
            fields=ctx.read_fields(RESOURCE,"download",row)
            if fields.get("original_file")!="PLAIN":
                raise PolicyDenied()
            original=InvoiceOriginal.objects.filter(invoice=row).first()
            if original is None:
                raise PolicyDenied()
            content=bytes(original.content)
            if sha256(content).hexdigest()!=original.sha256:
                raise ValidationError("原件校验失败。")
            record_read(actor=request.user,resource=RESOURCE,action="download",target=row.pk)
            name=original.filename if fields.get("original_name")=="PLAIN" else "invoice."+original.filename.rsplit(".",1)[-1]
            response=HttpResponse(content,content_type=original.media_type)
            response["Content-Disposition"]=content_disposition_header(True,name)
            response["Cache-Control"]="private, no-store"
            response["X-Content-Type-Options"]="nosniff"
            return response
