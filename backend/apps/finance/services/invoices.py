"""登记实际发票及更正版本，通过项目确认锁发布开票事实。调用方在财务授权事务内执行。"""
import hashlib
import json
from datetime import datetime, time
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db.models import Max
from django.utils import timezone
from apps.pm.models import Project
from apps.pm.services.finance_inputs import record_settlement_feedback, confirm_settlement_feedback
from ..invoice_declaration import AMEND, EDIT, HEAD
from ..invoice_models import Invoice

OPTIONAL = {"net_amount","tax_amount","invoice_code"}
REQUIRED = set(HEAD) - OPTIONAL


def fingerprint(values):
    return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False,default=str,separators=(",",":")).encode()).hexdigest()


def token(text):
    if not isinstance(text,str) or not 1 <= len(text.strip()) <= 64:
        raise ValidationError("请求标识无效。")
    return text.strip()


def validate_invoice(row):
    row.full_clean()
    if row.business_period_month.day != 1 or row.settlement_period_month.day != 1:
        raise ValidationError("月份须使用月首日期。")
    for field in ("gross_amount","net_amount","tax_amount"):
        value=getattr(row,field)
        if value is not None and (not value.is_finite() or value < Decimal(0)):
            raise ValidationError("开票金额须为非负人民币金额。")
    if row.net_amount is not None and row.tax_amount is not None and row.net_amount+row.tax_amount!=row.gross_amount:
        raise ValidationError("不含税金额加税额必须等于价税合计。")


def assign(row, values, allowed):
    if values.keys() - set(allowed):
        raise ValidationError("发票字段不合法。")
    for key,val in values.items():
        setattr(row,key,val.strip() if isinstance(val,str) else val)


def draft(project, values, actor, request_key):
    key=token(request_key)
    sig=fingerprint(["create",values])
    existing=Invoice.objects.filter(request_key=key).first()
    if existing:
        if existing.request_fingerprint!=sig:
            raise ValidationError("同一请求的内容已变化。")
        return existing
    if REQUIRED-values.keys() or values.keys()-set(HEAD):
        raise ValidationError("请填写开票必需字段。")
    row=Invoice(project=project,client_id=project.client_id,buyer_name=project.client.name,created_by=actor,updated_by=actor,
                request_key=key,request_fingerprint=sig)
    assign(row,{k:v for k,v in values.items() if k!="project_id"},EDIT)
    validate_invoice(row)
    row.save()
    return row


def current_confirmed(row):
    return not Invoice.objects.filter(invoice_key=row.invoice_key,revision_no__gt=row.revision_no,
                                      status_code__in=("CONFIRMED","DRAFT")).exists()


def apply_command(row, cmd, values, actor, request_key, expected):
    key=token(request_key)
    sig=fingerprint([cmd,row.pk,values,expected])
    if key==row.last_request:
        if sig!=row.last_fingerprint:
            raise ValidationError("重复请求的内容不符。")
        return
    if type(expected) is not int or expected != row.action_version:
        raise ValidationError("单据已变化，请刷新。")
    if cmd=="revise":
        if row.status_code!="CONFIRMED" or not current_confirmed(row):
            raise ValidationError("必须从当前有效版更正。")
        reason=values.get("correction_reason")
        if not isinstance(reason,str) or not reason.strip():
            raise ValidationError("请填写更正原因。")
        latest=Invoice.objects.filter(invoice_key=row.invoice_key).aggregate(n=Max("revision_no"))["n"]
        changed=Invoice(invoice_key=row.invoice_key,revision_no=latest+1,supersedes=row,client_id=row.client_id,
                        buyer_name=row.buyer_name,created_by=actor,updated_by=actor,request_key=key,request_fingerprint=sig,
                        **{k:getattr(row,k) for k in HEAD})
        assign(changed,values,AMEND)
        validate_invoice(changed)
        changed.save()
    else:
        if row.status_code!="DRAFT":
            raise ValidationError("仅草稿可执行此操作。")
        if cmd=="update":
            allowed=AMEND if row.supersedes_id else EDIT
            assign(row,values,allowed)
        elif cmd=="void":
            row.status_code="VOID"
        elif cmd=="confirm":
            validate_invoice(row)
            if row.supersedes_id is None:
                row.external_identity=fingerprint([row.subject_code.upper(),row.invoice_type.upper(),
                                                   row.invoice_code.upper(),row.invoice_no.upper()])
            # 反馈和确认在同一项目锁及事务中；选择新版本时不重复累计原金额。
            feedback=record_settlement_feedback(
                project_id=row.project_id,feedback_key="FININV-"+str(row.invoice_key),feedback_kind_code="INVOICE",
                financial_record_key=row.invoice_no,business_period_month=row.business_period_month,
                settlement_period_month=row.settlement_period_month,invoice_amount=row.gross_amount,tax_amount=row.tax_amount,
                occurred_at=timezone.make_aware(datetime.combine(row.issued_on,time.min)),
                source_system_code="MBOSS_INVOICE",source_record_key=row.source_record_key,source_line_key=str(row.invoice_key),
                source_version_key=str(row.revision_no),supersedes_id=row.supersedes.feedback_id if row.supersedes_id else None,
                correction_reason=row.correction_reason or None,actor_id=actor.pk)
            confirm_settlement_feedback(feedback.pk,actor_id=actor.pk)
            row.feedback=feedback
            row.confirmed_by=actor
            row.confirmed_at=timezone.now()
            row.status_code="CONFIRMED"
        else:
            raise ValidationError("开票操作无效。")
    row.updated_by=actor
    row.action_version+=1
    row.last_request=key
    row.last_fingerprint=sig
    validate_invoice(row)
    row.save()
