"""财报版本、私有原件和授权审计在同一办理事务内提交。"""
from datetime import date
from hashlib import sha256
import json
import secrets
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.infra.models import DictionaryItem
from apps.infra.services.authorization_audit import record_change, record_read
from apps.infra.services.private_files import filename, private_path, validate_content
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from ..statement_declaration import RESOURCE, WRITE
from ..statement_models import FinancialStatement

SUBJECT_DICTIONARY = "financial_statement_subject"
GROUP_FIELDS = ("subject_code", "kind", "period_start", "period_end", "revision_no", "status")


def subjects():
    """选项来自受控字典，停用主体的历史原单继续按上传快照展示。"""
    return DictionaryItem.objects.filter(dictionary__code=SUBJECT_DICTIONARY, dictionary__is_active=True,
                                         is_active=True).order_by("sort_order", "id")


def period_day(value):
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("请填写有效日期。") from exc
    if day.isoformat() != value:
        raise ValidationError("请使用年-月-日。")
    return day


def draft(actor, data, upload, key):
    """创建或重送草稿。上一版本检查与独占存证串行完成，失败仅回收本次新文件。"""
    try:
        key = UUID(str(key))
        expected = int(data["expected_revision"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValidationError("版本或提交凭据无效。") from exc
    if expected < 0 or str(expected) != data["expected_revision"]:
        raise ValidationError("版本无效。")
    kind = data["kind"]
    if kind not in ("BALANCE", "PROFIT") or (kind == "BALANCE" and data.get("period_start")):
        raise ValidationError("报表种类或期间无效。")
    end = period_day(data["period_end"])
    start = period_day(data.get("period_start")) if kind == "PROFIT" else None
    if start and start > end:
        raise ValidationError("起始日不能晚于截止日。")
    note = data.get("remark", "").strip()
    if len(note) > 255 or (expected and not note):
        raise ValidationError("换版须填写不超过 255 字的说明。")
    period = end.isoformat() if start is None else f"{start}/{end}"
    name = filename(upload.name)
    if name.rsplit(".", 1)[-1].lower() not in ("xlsx", "pdf"):
        raise ValidationError("请上传 XLSX 或 PDF 财报。")
    if not 0 < upload.size <= settings.MBOSS_FILE_MAX_BYTES:
        raise ValidationError("请核对文件大小。")
    content = upload.read(settings.MBOSS_FILE_MAX_BYTES + 1)
    if len(content) != upload.size:
        raise ValidationError("文件长度不一致。")
    media = validate_content(name, content)
    digest = sha256(content).hexdigest()
    signature = sha256(json.dumps([data["subject_code"], kind, period, expected, note, name, digest],
                                  ensure_ascii=False).encode()).hexdigest()
    created_path = None
    try:
        with transaction.atomic(durable=True), control_transaction():
            policy = for_user(actor)
            target = policy.require_create(RESOURCE, {})
            policy.require_write_fields(RESOURCE, "create", target, WRITE)
            policy.require_query_fields(RESOURCE, "view", GROUP_FIELDS)
            replay = FinancialStatement.objects.filter(request_key=key, uploaded_by=actor).first()
            if replay:
                if replay.fingerprint != signature:
                    raise ValidationError("相同提交凭据对应的文件或元数据已变化。")
                return
            subject = subjects().select_for_update().filter(code=data["subject_code"]).first()
            if not subject:
                raise ValidationError("请选择启用的财务主体。")
            group = FinancialStatement.objects.filter(subject_code=subject.code, kind=kind, period_key=period)
            last = group.order_by("-revision_no").first()
            if expected != (last.revision_no if last else 0) or (last and last.status == "DRAFT"):
                raise ValidationError("已有新版本或待处理草稿，请重新查询。")
            key_on_disk = secrets.token_hex(32)
            path = private_path(key_on_disk, create=True)
            with path.open("xb") as output:
                created_path = path
                output.write(content)
            row = FinancialStatement.objects.create(subject_code=subject.code, subject_name=subject.name,
                kind=kind, period_start=start, period_end=end, period_key=period, supersedes=last,
                revision_no=expected+1, filename=name, media_type=media, storage_key=key_on_disk,
                size_bytes=len(content), sha256=digest, remark=note, uploaded_by=actor, request_key=key, fingerprint=signature)
            record_change(actor=actor, action="policy.write", target=row, resource=RESOURCE+".action.create")
    except Exception:
        if created_path:
            created_path.unlink(missing_ok=True)
        raise


def authorized_row(policy, pk, action):
    row = policy.scope(RESOURCE, "view").filter(FinancialStatement.objects.all()).filter(pk=pk).first()
    if row is None:
        raise PolicyDenied()
    policy.require_object(RESOURCE, action, row)
    return row


def transition(actor, pk, action, reason=""):
    """发布后旧版进入历史；撤销只关闭该原件访问，不自动重新启用历史版。"""
    with control_transaction():
        policy = for_user(actor)
        row = authorized_row(policy, pk, action)
        policy.require_query_fields(RESOURCE, "view", GROUP_FIELDS)
        if action == "publish":
            if row.status == "PUBLISHED":
                return
            if row.status != "DRAFT":
                raise ValidationError("只能发布草稿。")
            FinancialStatement.objects.filter(subject_code=row.subject_code, kind=row.kind, period_key=row.period_key,
                                              status="PUBLISHED").update(status="SUPERSEDED")
            row.status, row.published_at, row.published_by = "PUBLISHED", timezone.now(), actor
            row.save(update_fields=("status", "published_at", "published_by"))
        else:
            policy.require_write_fields(RESOURCE, action, row, ("withdraw_reason",))
            if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 255:
                raise ValidationError("撤销需要填写原因。")
            if row.status == "WITHDRAWN" and row.withdraw_reason == reason.strip():
                return
            if row.status not in ("PUBLISHED", "DRAFT", "SUPERSEDED"):
                raise ValidationError("此版本已经撤销，请刷新。")
            row.status, row.withdrawn_at, row.withdrawn_by = "WITHDRAWN", timezone.now(), actor
            row.withdraw_reason = reason.strip()
            row.save(update_fields=("status", "withdrawn_at", "withdrawn_by", "withdraw_reason"))
        record_change(actor=actor, action="policy.write", resource=RESOURCE+".action."+action, target=row)


def download(actor, pk):
    """一版一原件，下载时重新核实原件字段权限及当前状态，并校验长度和 SHA256。"""
    with transaction.atomic(durable=True), control_transaction():
        policy = for_user(actor)
        row = authorized_row(policy, pk, "download")
        read = policy.read_fields(RESOURCE, "download", row)
        if row.status == "WITHDRAWN" or read.get("content") != "PLAIN":
            raise PolicyDenied()
        with private_path(row.storage_key).open("rb") as source:
            content = source.read(row.size_bytes+1)
        if len(content) != row.size_bytes or sha256(content).hexdigest() != row.sha256:
            raise ValidationError("财报原件校验失败。")
        name = row.filename if read.get("filename") == "PLAIN" else "statement."+row.filename.rsplit(".",1)[-1]
        record_read(actor=actor, resource=RESOURCE, action="download", target=row.pk)
        return content, name, row.media_type
