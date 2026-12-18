"""开票交付与应收催收，写入时在统一授权事务内重新校验原单。"""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.core.models import User
from apps.finance import daily_models as dm
from apps.finance.bank_workbench import plain
from apps.finance.invoice_models import Invoice
from apps.finance.models import Receivable
from apps.finance.services import daily_finance as daily, invoices, receivables as ar
from apps.finance.workbench import _data, _date, _fields, _positive_key
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change
from apps.pm.models import Project
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user

APP="finance.invoice_application"
FOLLOW="finance.collection_follow"
APP_FIELDS=("project_id","buyer","amount","wanted_on","note","invoice_no","recipient","channel","history")
TOUCH_FIELDS=("owner","note","next_on","promised_on","history")
AR_FIELDS=("receivable_no","balance","project_id","status_code","recognized_on","due_on","overdue_days")
APP_WRITE={
    "issue":("invoice_no",),"return_request":("note",),"deliver":("recipient","channel","note"),
    "resubmit":("buyer","amount","wanted_on","note"),
}


def can_write(policy,code,action,row,fields):
    try:
        policy.require_write_fields(code,action,row,fields)
        return True
    except PolicyDenied:
        return False


def page_response(request,items,render=lambda item:item,extra=(),metadata=None):
    pager=APIPagination()
    pager.allowed_query_params=(*pager.allowed_query_params,*extra)
    page=pager.paginate_queryset(items,request)
    response=pager.get_paginated_response([render(item) for item in page])
    response.data.update(metadata or {})
    return response


def changed(request,row,code,action):
    record_change(actor=request.user,action="policy.write",target=row,resource=code+".action."+action)


class Applications(ResourceAPIView):
    resource_code=APP
    action_map={"get":"view","post":"create"}
    projects=False

    @projected_list
    def get(self,request):
        if self.projects:
            create_fields=("project_id","buyer","amount","wanted_on","note")
            allowed=self.policy.departments_with_access(APP,"create",writable_fields=create_fields)
            names=self.policy.departments_with_access("pm.project","view",plain_fields=("name",))
            rows=Project.objects.filter(department_id__in=allowed).filter(department_id__in=names).order_by("name","pk")
            return page_response(request,rows,lambda r:{"id":r.pk,"name":r.name})
        visible=self.policy.departments_with_access(APP,"view",plain_fields=APP_FIELDS)
        projects=self.policy.departments_with_access("pm.project","view",plain_fields=("name",))
        rows=dm.InvoiceApplication.objects.filter(project__department_id__in=visible).filter(project__department_id__in=projects)
        rows=rows.select_related("project","invoice","requester").prefetch_related("events__actor","events__invoice").order_by("-pk")
        invoice_create=set(self.policy.departments_with_access("finance.invoice","create",writable_fields=invoices.REQUIRED).values_list("pk",flat=True))
        invoice_confirm=set(self.policy.departments_with_access("finance.invoice","confirm").values_list("pk",flat=True))
        def present(r):
            states={"REQUESTED":["issue","return_request"],"ISSUED":["issue","deliver","return_request"],"RETURNED":["resubmit"]}
            actions=[k for k in states.get(r.state,[]) if can_write(self.policy,APP,k,r,APP_WRITE[k])
                     and (k!="resubmit" or r.requester_id==request.user.pk)]
            history=[{"state":e.state,"actor":e.actor.display_name or e.actor.username,"at":e.created_at,
                "note":e.note,"recipient":e.recipient,"channel":e.channel} for e in r.events.all()]
            # 流转中只向业务办理人提供关联票号，原票及原件继续执行发票台账权限。
            return {"id":r.pk,"brand":r.project.name,"buyer":r.buyer,"amount":str(r.amount),"wanted_on":r.wanted_on,
                "state":r.state,"version":r.version,"invoice_no":r.invoice.invoice_no if r.invoice_id else "",
                "invoice_id":r.invoice_id,"history":history,"actions":actions,
                "can_register":"issue" in actions and r.project.department_id in invoice_create and r.project.department_id in invoice_confirm}
        cap=self.policy.create_capabilities(APP,APP_FIELDS[:5])
        return page_response(request,rows,present,metadata={"can_create":set(APP_FIELDS[:5])<=set(cap["create_fields"])})

    def post(self,request,pk=None):
        validate_query(request)
        with control_transaction():
            if self.action=="create":
                values=_data(request,("project_id","buyer","amount","wanted_on","note","request_key"))
                project=self.policy.scope("pm.project","view").get(Project.objects.select_for_update(),_positive_key(values["project_id"]))
                plain(self.policy,"pm.project",project,("name",))
                owner=self.policy.require_create(APP,{"ownership":Ownership(department_id=project.department_id)})
                self.policy.require_write_fields(APP,"create",owner,APP_FIELDS[:5])
                row=daily.request_invoice(project,values["buyer"],values["amount"],_date(values["wanted_on"]),values["note"],values["request_key"],request.user)
            else:
                row=self.policy.scope(APP,self.action).get(dm.InvoiceApplication.objects.select_for_update().select_related("project"),pk)
                plain(self.policy,APP,row,APP_FIELDS)
                plain(self.policy,"pm.project",row.project,("name",))
                fields=APP_WRITE[self.action]
                values=_data(request,("version",*fields),("original",) if self.action=="issue" else ())
                self.policy.require_write_fields(APP,self.action,row,fields)
                invoice=None
                if self.action=="issue":
                    visible=self.policy.departments_with_access("finance.invoice","view",plain_fields=(
                        "invoice_no","project_id","buyer_name","gross_amount","status_code","revision_no","exception_kind","cancellation_on"))
                    if "original" in values:
                        if not visible.filter(pk=row.project.department_id).exists():
                            raise PolicyDenied()
                        original=_fields(values["original"],("issued_on","business_period_month","settlement_period_month","issuer_name","subject_code","invoice_type"))
                        if _date(original["issued_on"])>timezone.localdate():
                            raise ValidationError("实际开票日不能晚于今天。")
                        original.update(project_id=row.project_id,invoice_no=values["invoice_no"],gross_amount=str(row.amount),
                                        source_record_key=f"开票申请-{row.pk}")
                        ctx=self.policy
                        owner=ctx.require_create("finance.invoice",{"department_id":row.project.department_id})
                        ctx.require_write_fields("finance.invoice","create",owner,original.keys())
                        key=f"invoice-application-{row.pk}-v{row.version}"
                        issued=invoices.draft(row.project,original,request.user,key,application_buyer=row.buyer)
                        ctx.require_object("finance.invoice","confirm",issued)
                        invoices.apply_command(issued,"confirm",{},request.user,key+"-confirm",issued.action_version)
                        changed(request,issued,"finance.invoice","create")
                        changed(request,issued,"finance.invoice","confirm")
                    candidates=Invoice.objects.select_for_update().filter(project=row.project,project__department_id__in=visible,
                        invoice_no=values["invoice_no"],status_code="CONFIRMED")
                    matches=[i for i in candidates if daily.valid_invoice(row,i)]
                    if len(matches)!=1:
                        raise ValidationError("未找到唯一匹配的有效发票。")
                    invoice=matches[0]
                if self.action=="resubmit":
                    if row.requester_id!=request.user.pk:
                        raise PolicyDenied()
                    values["wanted_on"]=_date(values["wanted_on"])
                daily.advance_invoice(row,self.action,values["version"],request.user,invoice=invoice,
                    note=values.get("note",""),recipient=values.get("recipient",""),channel=values.get("channel",""),changes=values)
            changed(request,row,APP,self.action)
        return Response(status=204)


class Collections(ResourceAPIView):
    resource_code=FOLLOW
    action_map={"get":"view"}

    @projected_list
    def get(self,request):
        period=timezone.localdate()
        visible=self.policy.departments_with_access(FOLLOW,"view",plain_fields=TOUCH_FIELDS)
        sources=self.policy.departments_with_access("finance.receivable","view",plain_fields=AR_FIELDS)
        projects=self.policy.departments_with_access("pm.project","view",plain_fields=("name",))
        rows=Receivable.objects.filter(project__department_id__in=visible,status_code="CONFIRMED",recognized_on__lte=period)
        rows=rows.filter(project__department_id__in=sources).filter(project__department_id__in=projects)
        rows=ar._dated(rows,period).select_related("project").prefetch_related("contacts__actor","contacts__owner").order_by("due_on","pk")
        query=request.query_params.get("scope","open")
        if query not in ("open","mine","closed"):
            raise ValidationError("跟进范围无效。")
        items=[]
        for row in rows:
            facts=ar.receivable_payload(row,period)
            if facts["balance"] is None:
                continue
            paid=Decimal(facts["balance"])==0
            if paid!=(query=="closed"):
                continue
            history=sorted(row.contacts.all(),key=lambda v:v.pk)
            last=history[-1] if history else None
            if query=="closed" and not last or query=="mine" and (not last or last.owner_id!=request.user.pk):
                continue
            actions=[]
            if not paid and can_write(self.policy,FOLLOW,"assign",row,("owner","next_on","note")):
                actions.append("assign")
            if not paid and last and last.owner_id==request.user.pk and can_write(self.policy,FOLLOW,"follow",row,("note","next_on","promised_on")):
                actions.append("follow")
            items.append({"id":row.pk,"no":row.receivable_no,"brand":row.project.name,"balance":facts["balance"],
                "due_on":row.due_on,"overdue":facts["overdue_days"],"owner":last.owner.display_name if last else "",
                "next_on":last.next_on if last else None,"promised_on":last.promised_on if last else None,
                "previous":last.pk if last else 0,"actions":actions,"history":[{"kind":e.kind,"actor":e.actor.display_name or e.actor.username,
                    "owner":e.owner.display_name,"at":e.created_at,"balance":str(e.balance),"note":e.note,"next_on":e.next_on,"promised_on":e.promised_on} for e in history]})
        return page_response(request,items,extra=("scope",))

    def post(self,request,pk):
        validate_query(request)
        assign=self.action=="assign"
        fields=("owner","note","next_on") if assign else ("note","next_on","promised_on")
        values=_data(request,("previous","request_key",*fields))
        with control_transaction():
            row=self.policy.scope(FOLLOW,self.action).get(Receivable.objects.select_for_update().select_related("project"),pk)
            plain(self.policy,FOLLOW,row,TOUCH_FIELDS)
            plain(self.policy,"pm.project",row.project,("name",))
            plain(self.policy,"finance.receivable",row,AR_FIELDS)
            self.policy.require_write_fields(FOLLOW,self.action,row,fields)
            owner=request.user
            if assign:
                owner=User.objects.filter(username=values["owner"],is_active=True).first()
                if owner is None:
                    raise PolicyDenied()
                target=for_user(owner)
                plain(target,FOLLOW,row,TOUCH_FIELDS)
                plain(target,"pm.project",row.project,("name",))
                plain(target,"finance.receivable",row,AR_FIELDS)
                target.require_write_fields(FOLLOW,"follow",row,("note","next_on","promised_on"))
            day=timezone.localdate()
            fact=ar.receivable_payload(ar._dated(Receivable.objects.filter(pk=row.pk),day).get(),day)
            daily.contact(row,Decimal(fact["balance"] or "0"),request.user,owner,self.action,values["note"],_date(values["next_on"]),
                _date(values["promised_on"]) if values.get("promised_on") else None,values["request_key"],values["previous"])
            changed(request,row,FOLLOW,self.action)
        return Response(status=204)
