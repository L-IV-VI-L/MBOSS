"""登记实际发票及更正版本，通过项目确认锁发布开票事实。调用方在财务授权事务内执行。"""
import hashlib
import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from django.core.exceptions import ValidationError
from django.db.models import Exists, Max, OuterRef, Sum
from django.utils import timezone
from django.utils.timezone import now
from apps.pm.finance_input_models import SettlementFeedback
from apps.pm.models import Project
from apps.pm.services.finance_inputs import confirm_settlement_feedback, record_settlement_feedback, with_current_settlement_feedback
from ..invoice_declaration import AMEND, EDIT, HEAD, EXCEPTION_REQUIRED, EXCEPTION_OPTIONAL
from ..invoice_models import Invoice

OPTIONAL = {"net_amount","tax_amount","invoice_code","settlement_feedback_id","initial_adjustment_reason"}
REQUIRED = set(HEAD) - OPTIONAL
BEIJING = ZoneInfo("Asia/Shanghai")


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
        if key == "initial_adjustment_reason" and not isinstance(val, str):
            raise ValidationError("首次调额理由须为文本。")
        setattr(row,key,val.strip() if isinstance(val,str) else val)


def invoice_settlement_sources(queryset):
    """选出可用于普通发票的确认版本；同项目同月的原单号沿用项目月台账的判重口径。"""
    current = with_current_settlement_feedback(SettlementFeedback.objects.filter(
        feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT))
    same_number = current.filter(
        project_id=OuterRef("project_id"), business_period_month=OuterRef("business_period_month"),
        financial_record_key=OuterRef("financial_record_key"),
    ).exclude(pk=OuterRef("pk"))
    return with_current_settlement_feedback(queryset).filter(
        ~Exists(same_number), feedback_kind_code=SettlementFeedback.Kind.SETTLEMENT, settlement_amount__gte=0)


def _settlement_reference(row):
    """调用方持有项目锁，登记或确认前重查同项目同业务月的有效原单。"""
    sources = invoice_settlement_sources(SettlementFeedback.objects.all())
    source = sources.filter(pk=row.settlement_feedback_id, project_id=row.project_id,
                            business_period_month=row.business_period_month).first()
    if source is None:
        raise ValidationError("结算依据已变化或不适用于该项目和业务月，请重新核对有效结算单。")
    return source


def _check_initial_amount(row):
    """首次普通登记比较原单全额与票面，更正版本沿用首次依据和理由。"""
    if row.settlement_feedback_id is None:
        if row.initial_adjustment_reason:
            raise ValidationError("首次调额理由需关联已确认结算单。")
    elif row.gross_amount != row.suggested_gross_amount and not row.initial_adjustment_reason:
        raise ValidationError("票面价税合计与结算原单全额不同，请填写首次调额理由。")


def draft(project, values, actor, request_key, *, application_buyer=None):
    key=token(request_key)
    sig=fingerprint(["create",values] if application_buyer is None else ["create",values,application_buyer])
    existing=Invoice.objects.filter(request_key=key).first()
    if existing:
        if existing.request_fingerprint!=sig:
            raise ValidationError("同一请求的内容已变化。")
        return existing
    if REQUIRED-values.keys() or values.keys()-set(HEAD):
        raise ValidationError("请填写开票必需字段。")
    row=Invoice(project=project,client_id=project.client_id,buyer_name=application_buyer or project.client.name,created_by=actor,updated_by=actor,
                request_key=key,request_fingerprint=sig)
    assign(row,{k:v for k,v in values.items() if k not in ("project_id", "settlement_feedback_id")},EDIT)
    source_id = values.get("settlement_feedback_id")
    if source_id is not None:
        if type(source_id) is not int or source_id <= 0:
            raise ValidationError("请选择有效的结算原单。")
        row.settlement_feedback_id = source_id
        row.suggested_gross_amount = _settlement_reference(row).settlement_amount
    validate_invoice(row)
    _check_initial_amount(row)
    row.save()
    return row


def current_confirmed(row):
    return not Invoice.objects.filter(invoice_key=row.invoice_key,revision_no__gt=row.revision_no,
                                      status_code__in=("CONFIRMED","DRAFT")).exists()


def correction_deadline(row):
    """首次确认的北京时间自然日为第零天，所有登记更正版本沿用这一截止日。"""
    if hasattr(row, "first_confirmation"):
        stamp = row.first_confirmation
    else:
        stamp = Invoice.objects.filter(invoice_key=row.invoice_key, revision_no=1).values_list("confirmed_at", flat=True).first()
    return timezone.localdate(stamp, BEIJING) + timedelta(days=30) if stamp else None


def command_available(row, command, deadline):
    """投影和锁内写入共用状态条件；过期更正草稿仍可作废。"""
    expired = deadline is not None and timezone.localdate(now(), BEIJING) > deadline
    if row.status_code == "DRAFT":
        return command == "void" or command in ("update", "confirm") and not (row.supersedes_id and expired)
    if row.status_code != "CONFIRMED":
        return False
    if command == "revise":
        linked = Invoice.objects.filter(exception_origin__invoice_key=row.invoice_key, status_code__in=("DRAFT", "CONFIRMED"))
        return not expired and current_confirmed(row) and not linked.exists()
    if command not in ("credit", "reissue", "replace") or Invoice.objects.filter(
        invoice_key=row.invoice_key, revision_no__gt=row.revision_no, status_code="CONFIRMED",
    ).exists():
        return False
    if command in ("credit", "replace"):
        if not expired or row.exception_kind == "CREDIT":
            return False
        exceptions = Invoice.objects.filter(exception_origin__invoice_key=row.invoice_key, status_code__in=("DRAFT", "CONFIRMED"))
        if command == "replace":
            return row.gross_amount > 0 and not exceptions.exists()
        return not exceptions.filter(exception_kind="REPLACE").exists() and _remaining_credit(row) > 0
    return row.exception_kind == "CREDIT" and current_confirmed(row) and not Invoice.objects.filter(
        exception_origin__invoice_key=row.invoice_key, exception_kind="REISSUE", status_code__in=("CONFIRMED", "DRAFT"),
    ).exists()


def _remaining_credit(origin, exclude_key=None):
    """以已确认的每张红票最新版本核对可冲金额；项目锁串行化实际确认。"""
    later = Invoice.objects.filter(invoice_key=OuterRef("invoice_key"), status_code="CONFIRMED", revision_no__gt=OuterRef("revision_no"))
    credits = Invoice.objects.filter(exception_origin__invoice_key=origin.invoice_key, exception_kind="CREDIT",
                                     status_code="CONFIRMED").filter(~Exists(later))
    if exclude_key:
        credits = credits.exclude(invoice_key=exclude_key)
    used = credits.aggregate(amount=Sum("gross_amount", default=Decimal("0")))["amount"]
    return origin.gross_amount - used


def _validate_exception(row):
    """冲红以正数登记票面，在项目反馈中按负数采用；重开对准已确认的红票。"""
    if not row.exception_origin_id:
        return
    origin = row.exception_origin
    if row.gross_amount <= 0 or row.issued_on < origin.issued_on:
        raise ValidationError("冲红或重开金额须大于零，开票日不能早于关联票据。")
    if row.exception_kind == "CREDIT" and row.gross_amount > _remaining_credit(origin, row.invoice_key):
        raise ValidationError("冲红金额超过原票剩余可冲金额。")
    if row.exception_kind == "REISSUE" and row.gross_amount > origin.gross_amount:
        raise ValidationError("重开金额不能超过关联红票已确认的冲红金额。")
    if row.exception_kind == "REPLACE":
        if not row.cancellation_on or row.cancellation_on < origin.issued_on:
            raise ValidationError("请填写实际作废或冲减生效日，不能早于原票开具日。")
        if row.gross_amount != origin.gross_amount:
            raise ValidationError("凭全额作废或冲减证明换开时，新票价税合计须等于原票全额。")
    if row.exception_kind in ("REPLACE", "CREDIT"):
        others = Invoice.objects.filter(exception_origin__invoice_key=origin.invoice_key, status_code__in=("DRAFT", "CONFIRMED")).exclude(invoice_key=row.invoice_key)
        if row.exception_kind == "CREDIT":
            others = others.filter(exception_kind="REPLACE")
        if others.exists():
            raise ValidationError("该原票已有冲红或全额换开办理记录，请核对关联票据。")


def _exception_draft(origin, command, values, actor, key, signature):
    """记录外部票据凭据，独立登记号码和原件，不覆盖原票或其确认时间。"""
    new = Invoice(project=origin.project, client_id=origin.client_id, buyer_name=origin.buyer_name,
                  subject_code=origin.subject_code, issuer_name=origin.issuer_name, invoice_type=origin.invoice_type,
                  exception_origin=origin, exception_kind={"credit":"CREDIT", "reissue":"REISSUE", "replace":"REPLACE"}[command],
                  created_by=actor, updated_by=actor, request_key=key, request_fingerprint=signature)
    allowed = (*EXCEPTION_REQUIRED, *EXCEPTION_OPTIONAL, "cancellation_on") if command == "replace" else (*EXCEPTION_REQUIRED, *EXCEPTION_OPTIONAL)
    assign(new, values, allowed)
    if not isinstance(new.exception_voucher, str) or not new.exception_voucher.strip():
        raise ValidationError("请填写实际冲红或重开凭据号。")
    new.source_record_key = new.exception_voucher
    validate_invoice(new)
    _validate_exception(new)
    new.save()


def _confirm_cancellation(row, actor):
    """以真实生效日和原票价税单独记冲销。同一凭据不可重复冲减其他原票。"""
    origin = row.exception_origin
    month = row.cancellation_on.replace(day=1)
    feedback = record_settlement_feedback(
        project_id=origin.project_id, feedback_key="FINVOID-" + str(origin.invoice_key), feedback_kind_code="INVOICE",
        financial_record_key=row.exception_voucher, related_financial_record_key=origin.invoice_no,
        business_period_month=month, settlement_period_month=month,
        occurred_at=timezone.make_aware(datetime.combine(row.cancellation_on, time.min), BEIJING),
        invoice_amount=-origin.gross_amount, tax_amount=-origin.tax_amount if origin.tax_amount is not None else None,
        source_system_code="MBOSS_INVOICE_CANCEL", source_record_key=row.exception_voucher, source_line_key="ROOT",
        source_version_key="1", actor_id=actor.pk)
    return confirm_settlement_feedback(feedback.pk, actor_id=actor.pk)


def apply_command(row, cmd, values, actor, request_key, expected):
    key=token(request_key)
    sig=fingerprint([cmd,row.pk,values,expected])
    if key==row.last_request:
        if sig!=row.last_fingerprint:
            raise ValidationError("重复请求的内容不符。")
        return
    if type(expected) is not int or expected != row.action_version:
        raise ValidationError("单据已变化，请刷新。")
    if not command_available(row, cmd, correction_deadline(row)):
        raise ValidationError("当前票据不能办理此操作。登记更正须在首次确认后第30个北京时间自然日结束前确认，超期请凭据另办冲红或重开。")
    if cmd in ("credit", "reissue", "replace"):
        _exception_draft(row, cmd, values, actor, key, sig)
    elif cmd=="revise":
        if row.status_code!="CONFIRMED" or not current_confirmed(row):
            raise ValidationError("必须从当前有效版更正。")
        reason=values.get("correction_reason")
        if not isinstance(reason,str) or not reason.strip():
            raise ValidationError("请填写更正原因。")
        latest=Invoice.objects.filter(invoice_key=row.invoice_key).aggregate(n=Max("revision_no"))["n"]
        changed=Invoice(invoice_key=row.invoice_key,revision_no=latest+1,supersedes=row,client_id=row.client_id,
                        buyer_name=row.buyer_name,created_by=actor,updated_by=actor,request_key=key,request_fingerprint=sig,
                        suggested_gross_amount=row.suggested_gross_amount,
                        exception_origin_id=row.exception_origin_id,exception_voucher=row.exception_voucher,exception_kind=row.exception_kind,
                        cancellation_on=row.cancellation_on, cancellation_feedback_id=row.cancellation_feedback_id,
                        **{k:getattr(row,k) for k in HEAD})
        assign(changed,values,AMEND)
        validate_invoice(changed)
        _validate_exception(changed)
        changed.save()
    else:
        if row.status_code!="DRAFT":
            raise ValidationError("仅草稿可执行此操作。")
        if cmd=="update":
            allowed=AMEND if row.supersedes_id else EDIT
            if row.exception_origin_id and not row.supersedes_id:
                allowed = tuple(k for k in (*EXCEPTION_REQUIRED, *EXCEPTION_OPTIONAL) if k != "exception_voucher")
            assign(row,values,allowed)
            validate_invoice(row)
            if not row.supersedes_id and not row.exception_origin_id:
                if row.settlement_feedback_id and row.business_period_month != row.settlement_feedback.business_period_month:
                    raise ValidationError("业务月须与采用的结算原单一致。")
                _check_initial_amount(row)
            _validate_exception(row)
        elif cmd=="void":
            row.status_code="VOID"
        elif cmd=="confirm":
            validate_invoice(row)
            _validate_exception(row)
            if not row.supersedes_id and not row.exception_origin_id:
                if row.settlement_feedback_id and _settlement_reference(row).settlement_amount != row.suggested_gross_amount:
                    raise ValidationError("结算参考金额已变化，请重新核对原单。")
                _check_initial_amount(row)
            sign = -1 if row.exception_kind == "CREDIT" else 1
            if row.supersedes_id is None:
                row.external_identity=fingerprint([row.subject_code.upper(),row.invoice_type.upper(),
                                                   row.invoice_code.upper(),row.invoice_no.upper()])
                if row.exception_kind == "REPLACE":
                    row.cancellation_feedback = _confirm_cancellation(row, actor)
            # 反馈和确认在同一项目锁及事务中；选择新版本时不重复累计原金额。
            feedback=record_settlement_feedback(
                project_id=row.project_id,feedback_key="FININV-"+str(row.invoice_key),feedback_kind_code="INVOICE",
                financial_record_key=row.invoice_no,business_period_month=row.business_period_month,
                settlement_period_month=row.settlement_period_month,invoice_amount=sign * row.gross_amount,
                tax_amount=sign * row.tax_amount if row.tax_amount is not None else None,
                related_financial_record_key=row.exception_origin.invoice_no if row.exception_origin_id else None,
                occurred_at=timezone.make_aware(datetime.combine(row.issued_on,time.min)),
                source_system_code="MBOSS_INVOICE",source_record_key=row.source_record_key,source_line_key=str(row.invoice_key),
                source_version_key=str(row.revision_no),supersedes_id=row.supersedes.feedback_id if row.supersedes_id else None,
                correction_reason=row.correction_reason or None,actor_id=actor.pk)
            confirm_settlement_feedback(feedback.pk,actor_id=actor.pk)
            row.feedback=feedback
            row.confirmed_by=actor
            row.confirmed_at=now()
            row.status_code="CONFIRMED"
        else:
            raise ValidationError("开票操作无效。")
    row.updated_by=actor
    row.action_version+=1
    row.last_request=key
    row.last_fingerprint=sig
    validate_invoice(row)
    row.save()
