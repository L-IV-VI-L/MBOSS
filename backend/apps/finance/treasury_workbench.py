"""付款安排与日终对账。会计支出来自已办理付款，计划本身不产生支出。"""
from datetime import timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.finance import daily_models as dm
from apps.finance.bank_workbench import plain
from apps.finance.daily_workbench import can_write, changed, page_response
from apps.finance.models import Reimbursement
from apps.finance.payment_models import ReimbursementPaymentLine
from apps.finance.services import daily_finance as daily, payments, maintenance
from apps.finance.workbench import _data, _date, _positive_key, payable_data
from apps.infra.api.pagination import validate_query
from apps.org.models import Department
from apps.pm.finance_input_models import ExpenseInput
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money

PAY="finance.payment_queue"
CASH="finance.cash_day"
EXP="finance.reimbursement"
CASH_READ=("account_ref","day","opening","bank_balance","note","summary","amount","reference")
RECONCILE=("account_ref","day","opening","bank_balance","note")
DEBIT=("account_ref","day","amount","reference","note")


def book_payment(policy,pk,values,account,actor):
    """同一终审付款行只归一个账户，已付原单补记账户也走这里。"""
    row=policy.scope(PAY,"pay").get(Reimbursement.objects.select_for_update(),pk)
    plain(policy,PAY,row,("summary","account_ref"))
    policy.require_write_fields(PAY,"pay",row,("account_ref",))
    plain(policy,EXP,row,("voucher_no","payment_reference","paid_on","payment_history","paid_amount"))
    approval=payments.final_approval(row)
    payment=ReimbursementPaymentLine.objects.get(approval=approval,line_no=int(values["approved_line_no"]),
                                                  payment_reference=values["payment_reference"].strip())
    return daily.debit(row.department_id,account,payment.payment_reference,payment.paid_on,payment.paid_amount,
                       row.voucher_no,actor,payment)


class PaymentQueue(ResourceAPIView):
    resource_code=PAY
    action_map={"get":"view"}

    @projected_list
    def get(self,request):
        validate_query(request,("day","scope","page","page_size"))
        day=_date(request.query_params["day"]) if "day" in request.query_params else timezone.localdate()
        scope=request.query_params.get("scope","due")
        if scope not in ("due","unplanned","all","unbooked"):
            raise ValidationError("付款范围无效。")
        depts=self.policy.departments_with_access(PAY,"view",plain_fields=("summary","account_ref","planned_on"))
        rows=self.policy.scope(EXP,"view").filter(Reimbursement.objects.all()).filter(department_id__in=depts,status_code="APPROVED")
        result=[]
        for row in rows.order_by("pk"):
            try:
                plain(self.policy,EXP,row,("applicant_name_snapshot","voucher_no","payment_reference","paid_on","payment_history","paid_amount"))
                data=payable_data(self.policy,row)
            except PolicyDenied:
                continue
            approval=payments.final_approval(row)
            plans={p.line_no:p for p in dm.PaymentPlan.objects.filter(approval=approval)}
            for part in data["results"]:
                remaining=part.get("remaining_amount")
                if remaining is None:
                    continue
                line=part["approved_line_no"]
                plan=plans.get(line)
                info={"id":row.pk,"line":line,"voucher":row.voucher_no,"payee":row.applicant_name_snapshot,
                    "description":part["description"],"remaining":remaining,"planned_on":plan.planned_on if plan else None,
                    "version":plan.version if plan else 0,"action_version":data["action_version"],"actions":[]}
                if scope=="unbooked":
                    legacy=ReimbursementPaymentLine.objects.filter(approval=approval,line_no=line,cashdebit__isnull=True)
                    for payment in legacy.order_by("paid_on","pk"):
                        result.append({**info,"payment_id":payment.pk,"reference":payment.payment_reference,
                            "paid_on":payment.paid_on,"amount":money.fmt(payment.paid_amount),
                            "actions":["attach"] if can_write(self.policy,PAY,"pay",row,("account_ref",)) else []})
                    continue
                if Decimal(remaining)<=0 or scope=="unplanned" and plan or scope=="due" and (not plan or plan.planned_on>day):
                    continue
                if can_write(self.policy,PAY,"schedule",row,("planned_on",)):
                    info["actions"].append("schedule")
                if can_write(self.policy,PAY,"pay",row,("account_ref",)):
                    info["actions"].append("pay")
                result.append(info)
        return page_response(request,result,extra=("day","scope"),metadata={"categories":[{"value":k,"name":v} for k,v in ExpenseInput.Category.choices]})

    def post(self,request,pk):
        validate_query(request)
        with control_transaction():
            row=self.policy.scope(PAY,self.action).get(Reimbursement.objects.select_for_update(),pk)
            plain(self.policy,PAY,row,("summary","account_ref","planned_on"))
            data=payable_data(self.policy,row)
            if self.action=="schedule":
                fields=_data(request,("line","version","planned_on"))
                self.policy.require_write_fields(PAY,"schedule",row,("planned_on",))
                line=next((p for p in data["results"] if p["approved_line_no"]==fields["line"]),None)
                if not line or Decimal(line.get("remaining_amount") or "0")<=0:
                    raise ValidationError("终审行无可付款余额。")
                daily.schedule(payments.final_approval(row),line["approved_line_no"],_date(fields["planned_on"]),request.user,fields["version"])
            else:
                fields=_data(request,("payment_id","account_ref"))
                payment=ReimbursementPaymentLine.objects.filter(pk=_positive_key(fields["payment_id"]),approval=payments.final_approval(row)).first()
                if not payment or not any(p["approved_line_no"]==payment.line_no and "remaining_amount" in p for p in data["results"]):
                    raise PolicyDenied()
                book_payment(self.policy,pk,{"approved_line_no":payment.line_no,"payment_reference":payment.payment_reference},
                             fields["account_ref"],request.user)
            changed(request,row,PAY,self.action)
        return Response(status=204)


def visible_sources(policy,account,start,end):
    heads,debits=daily.day_sources(account,start,end)
    banks=policy.departments_with_access("finance.bank_entry","view",plain_fields=("account_ref","bank_reference","occurred_at","amount"))
    scope=policy.departments_with_access(CASH,"view",plain_fields=CASH_READ)
    if heads.exclude(department_id__in=banks).exists() or heads.exclude(department_id__in=scope).exists() or debits.exclude(department_id__in=scope).exists():
        raise PolicyDenied()
    return heads,debits


class CashDays(ResourceAPIView):
    resource_code=CASH
    action_map={"get":"view"}

    def snapshot(self,values):
        try:
            department=_positive_key(int(values["department_id"]))
        except (TypeError,ValueError):
            raise ValidationError("经办部门无效。") from None
        owner=Ownership(department_id=department)
        if not Department.objects.filter(pk=department,is_active=True).exists():
            raise PolicyDenied()
        plain(self.policy,CASH,owner,CASH_READ)
        account=daily.text(values["account_ref"],80).upper()
        day=_date(values["day"])
        if day>timezone.localdate():
            raise ValidationError("不能核对未来日期。")
        versions=dm.CashDay.objects.filter(account_ref=account,day=day).order_by("-version")
        history=list(versions.select_related("actor"))
        previous=dm.CashDay.objects.filter(account_ref=account,day__lt=day).order_by("-day","-version").first()
        for check in [*history,previous]:
            if check:
                plain(self.policy,CASH,check,CASH_READ)
                if check.department_id!=department:
                    raise ValidationError("请沿用账户原核对部门。")
        opening=daily.currency(values.get("opening") or (history[0].opening if history else "0"))
        if previous:
            # 从首次留底的期初逐日滚动，历史补登或订正也纳入后一天的期初。
            first=dm.CashDay.objects.filter(account_ref=account,day__lt=day).order_by("day","-version").first()
            plain(self.policy,CASH,first,CASH_READ)
            heads,debits=visible_sources(self.policy,account,first.day,day-timedelta(days=1))
            inc,out=daily.day_totals(heads,debits)
            opening=money.sub(money.add(first.opening,inc),out)
        bank=daily.currency(values.get("bank_balance") or (history[0].bank_balance if history else "0"))
        heads,debits=visible_sources(self.policy,account,day,day)
        totals=daily.day_result(opening,bank,heads,debits)
        return owner,account,day,history,previous,heads,debits,totals

    @projected_list
    def get(self,request):
        if not request.query_params:
            depts=self.policy.departments_with_access(CASH,"view",plain_fields=CASH_READ)
            return Response({"departments":list(depts.filter(is_active=True).order_by("name").values("id","name"))})
        validate_query(request,("department_id","account_ref","day","opening","bank_balance"))
        if not {"department_id","account_ref","day"}<=request.query_params.keys():
            raise ValidationError("请选账户、部门和日期。")
        owner,account,day,history,previous,heads,debits,t=self.snapshot(request.query_params)
        last=history[0] if history else None
        stale=bool(last and (last.source_hash!=t["source_hash"] or last.opening!=t["opening"]))
        return Response({**{k:money.fmt(v) for k,v in t.items() if k!="source_hash"},"opening_fixed":bool(previous),
            "version":last.version if last else 0,"stale":stale,"note":last.note if last else "","source_hash":t["source_hash"],
            "can_save":can_write(self.policy,CASH,"reconcile",owner,RECONCILE),
            "can_debit":can_write(self.policy,CASH,"debit",owner,DEBIT),
            "sources":[*({"kind":"银行收款","reference":e.bank_reference,"amount":money.fmt(e.amount)} for e in heads),
                       *({"kind":"报销实付" if e.payment_id else "其他支出","reference":e.reference,"amount":money.fmt(e.amount)} for e in debits)],
            "history":[{"version":c.version,"at":c.created_at,"actor":c.actor.display_name,"note":c.note,
                "difference":money.fmt(c.bank_balance-(c.opening+c.incoming-c.outgoing))} for c in history]})

    def post(self,request):
        validate_query(request)
        with control_transaction():
            if self.action=="debit":
                values=_data(request,("department_id",*DEBIT))
                owner=Ownership(department_id=_positive_key(values["department_id"]))
                plain(self.policy,CASH,owner,CASH_READ)
                self.policy.require_write_fields(CASH,"debit",owner,DEBIT)
                if not Department.objects.filter(pk=owner.department_id,is_active=True).exists():
                    raise PolicyDenied()
                obj=daily.debit(owner.department_id,values["account_ref"],values["reference"],_date(values["day"]),
                                values["amount"],values["note"],request.user)
            else:
                values=_data(request,("department_id","version",*RECONCILE,"expected_sources"))
                owner,account,day,history,previous,heads,debits,t=self.snapshot(values)
                self.policy.require_write_fields(CASH,"reconcile",owner,RECONCILE)
                if values["expected_sources"]!=[money.fmt(t["incoming"]),money.fmt(t["outgoing"]),money.fmt(t["opening"]),t["source_hash"]]:
                    raise ValidationError("收支或期初已变化，请重新核对。")
                obj=daily.save_day(account,day,owner.department_id,request.user,values["version"],values["note"],t)
            changed(request,obj,CASH,self.action)
        return Response(status=204)
