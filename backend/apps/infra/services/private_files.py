"""私有文件生命周期：可信归属、受限输入、私有存储和逐次下载授权。"""

from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import secrets
import unicodedata
from zipfile import BadZipFile, ZipFile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.infra.models import PrivateFile
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user


RESOURCE = "infra.file"
METADATA = ("id", "created_at", "filename", "size_bytes", "media_type", "expires_at")
TYPES = {"txt": "text/plain", "csv": "text/csv", "pdf": "application/pdf",
         "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


class FileTooLarge(ValidationError):
    """在读取请求正文之前或过程中发现单文件超限。"""


def filename(value):
    """文件名仅作显示，拒绝路径、设备名和不可见控制符，不作为磁盘路径。"""
    if not isinstance(value, str):
        raise ValidationError("文件名无效。")
    value = unicodedata.normalize("NFC", value)
    if (not value or len(value) > 128 or value != value.strip(" .")
        or any(char in '/\\:*?"<>|' or unicodedata.category(char).startswith("C") for char in value)
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", value.split(".")[0])):
        raise ValidationError("文件名无效。")
    if value.rsplit(".", 1)[-1].lower() not in TYPES or "." not in value:
        raise ValidationError("文件类型不支持。")
    return value


def validate_content(name, content):
    """只做格式和压缩包结构筛选，不解析业务内容，也不代表病毒扫描。"""
    suffix = name.rsplit(".", 1)[-1].lower()
    valid = False
    if suffix in {"txt", "csv"}:
        try:
            text = content.decode("utf-8-sig")
            valid = not any(ord(char) < 32 and char not in "\r\n\t" for char in text)
        except UnicodeDecodeError:
            pass
    elif suffix == "pdf":
        valid = content.startswith(b"%PDF-")
    elif suffix == "png":
        valid = content.startswith(b"\x89PNG\r\n\x1a\n")
    elif suffix in {"jpg", "jpeg"}:
        valid = content.startswith(b"\xff\xd8\xff")
    else:
        try:
            with ZipFile(BytesIO(content)) as archive:
                entries = archive.infolist()
                names = {item.filename for item in entries}
                required = "xl/workbook.xml" if suffix == "xlsx" else "word/document.xml"
                valid = (0 < len(entries) <= 2000 and sum(item.file_size for item in entries) <= 50 * 1024 * 1024
                         and {"[Content_Types].xml", required} <= names)
                for item in entries:
                    parts = item.filename.replace("\\", "/").split("/")
                    lower = item.filename.lower()
                    if (item.flag_bits & 1 or ".." in parts or item.filename.startswith(("/", "\\"))
                        or ":" in item.filename or "vbaproject" in lower or "/activex/" in lower
                        or "/embeddings/" in lower):
                        valid = False
        except (BadZipFile, ValueError, OSError):
            pass
    if not valid:
        raise ValidationError("文件内容与允许格式不匹配。")
    return TYPES[suffix]


def private_path(key, *, create=False):
    """限制到运行目录下固定根目录，拒绝链接；部署账号须独占目录写权限。"""
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValidationError("存储标识无效。")
    root = Path(settings.MBOSS_PRIVATE_FILE_ROOT).absolute()
    runtime = Path(settings.MBOSS_RUNTIME_ROOT).absolute()
    if root == runtime or not root.is_relative_to(runtime):
        raise ValidationError("私有目录配置无效。")
    target = root / key
    # 同时拒绝 Windows junction 和符号链接，不能仅检查解析后的最终路径。
    for node in (target, *target.parents):
        if node.is_symlink() or node.is_junction():
            raise ValidationError("私有目录不能经过链接。")
    if root.resolve() != root or runtime.resolve() != runtime:
        raise ValidationError("私有目录配置无效。")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return target


def create_target(context):
    """每次从当前账号读取可信归属，上传调用方不能传入员工或部门。"""
    actor = context.current_user()
    values = {"owner_user_id": actor.pk, "department_id": actor.department_id}
    target = context.require_create(RESOURCE, values)
    context.require_write_fields(RESOURCE, "create", target, ("filename", "content"))
    return values


def can_upload(*, actor):
    """页面提示不缓存，真正上传仍在提交事务中复核。"""
    try:
        create_target(for_user(actor))
        return True
    except PolicyDenied:
        return False


def active_rows(context, action):
    """范围、撤销与过期条件先于计数、分页和对象查找。"""
    context.require_action(RESOURCE, action)
    return context.scope(RESOURCE, action).filter(PrivateFile.objects.filter(
        revoked_at__isnull=True, expires_at__gt=timezone.now())).order_by("pk")


def rows(*, actor):
    """只返回当前可查看且仍有效的元数据行。"""
    return active_rows(for_user(actor), "view")


def require_download(context, row):
    """download 自身必须有内容明文权，view 权和 MASKED 均不能代替。"""
    context.require_object(RESOURCE, "download", row)
    fields = context.read_fields(RESOURCE, "download", row)
    if fields.get("content") != "PLAIN":
        raise PolicyDenied()
    return fields


def output(*, actor, row):
    """只投影显式元信息，能力提示不暴露路径、摘要或内部归属。"""
    context = for_user(actor)
    result = context.project(RESOURCE, "view", row, {key: getattr(row, key) for key in METADATA})
    result.update(can_download=False, can_revoke=False)
    try:
        require_download(context, row)
        result["can_download"] = True
    except PolicyDenied:
        pass
    try:
        context.require_object(RESOURCE, "delete", row)
        result["can_revoke"] = True
    except PolicyDenied:
        pass
    return result


def upload(*, actor, name, stream, length):
    """有界读取并校验后写入新随机对象，元数据和审计同事务提交。

    length 是协议层已校验的整数；任何失败只清理本次独占创建的对象。
    进程崩溃跨存储残留不自动清理，避免误删既有用户文件。
    """
    create_target(for_user(actor))
    name = filename(name)
    if type(length) is not int or length <= 0:
        raise ValidationError("文件长度无效。")
    if length > settings.MBOSS_FILE_MAX_BYTES:
        raise FileTooLarge("文件超过限制。")
    content = stream.read(length + 1)
    if len(content) != length:
        raise ValidationError("文件长度与声明不符。")
    media_type = validate_content(name, content)
    key = secrets.token_hex(32)
    path = private_path(key, create=True)
    created = False
    try:
        with path.open("xb") as destination:
            created = True
            destination.write(content)
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(actor)
            values = create_target(context)
            row = PrivateFile(**values, filename=name, size_bytes=length, media_type=media_type,
                              storage_key=key, sha256=sha256(content).hexdigest(),
                              expires_at=timezone.now() + timedelta(seconds=settings.MBOSS_FILE_TTL_SECONDS))
            row.full_clean()
            row.save()
            record_change(actor=context.current_user(), action="file.create", target=row, resource=RESOURCE)
    except Exception:
        if created:
            path.unlink(missing_ok=True)
        raise


def get_active(context, action, pk):
    """不存在、过期、撤销、越界统一拒绝，避免通过状态探测对象存在性。"""
    row = active_rows(context, action).filter(pk=pk).first()
    if row is None or row.security_level != "protected":
        raise PolicyDenied()
    context.require_object(RESOURCE, action, row)
    return row


def download(*, actor, pk):
    """审计提交成功后交给响应关闭句柄；校验实际字节与入库摘要一致。

    每个新请求重查权限，已接受且开始传输的响应不支持中途追撤。
    """
    source = None
    try:
        with transaction.atomic(durable=True), control_transaction():
            context = for_user(actor)
            row = get_active(context, "download", pk)
            fields = require_download(context, row)
            source = private_path(row.storage_key).open("rb")
            if not 0 < row.size_bytes <= settings.MBOSS_FILE_MAX_BYTES:
                raise ValidationError("存储长度无效。")
            content = source.read(row.size_bytes + 1)
            if len(content) != row.size_bytes or sha256(content).hexdigest() != row.sha256:
                raise ValidationError("存储校验失败。")
            source.seek(0)
            if row.expires_at <= timezone.now():
                raise PolicyDenied()
            require_download(context, row)
            record_read(actor=context.current_user(), resource=RESOURCE, action="download", target=row.pk)
            name = filename(row.filename) if fields.get("filename") == "PLAIN" else f"file-{row.pk}.bin"
        return source, name
    except Exception:
        if source is not None:
            source.close()
        raise


def revoke(*, actor, pk):
    """逻辑撤销立即阻止后续读取，保留磁盘文件供后续保留策略处理。"""
    with transaction.atomic(durable=True), control_transaction():
        context = for_user(actor)
        row = get_active(context, "delete", pk)
        row.revoked_at = timezone.now()
        row.save(update_fields=("revoked_at",))
        record_change(actor=context.current_user(), action="file.revoke", target=row, resource=RESOURCE)
