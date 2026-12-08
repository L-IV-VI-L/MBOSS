"""预检并确认外部系统给出的主播名次，正式记录可按上传时的范围追溯到文件。"""

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO, StringIO
from itertools import islice
from zipfile import BadZipFile

from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Q
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from apps.infra.models import DictionaryItem
from apps.infra.services.authorization_audit import record_change
from apps.infra.services.private_files import filename, validate_content
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from ..external_rank_declaration import RESOURCE, WRITE
from ..external_rank_models import ExternalHostRank
from ..models import Project, ProjectMember

SOURCE_DICT = "host_rank_source"
SALT = "pm.external.host-rank.v1"
MAX_BYTES = 1024 * 1024
MAX_ROWS = 500
GROUP = ("project_id", "source_code", "metric", "period_start", "period_end")


def available_sources():
    return DictionaryItem.objects.filter(
        dictionary__code=SOURCE_DICT, dictionary__is_active=True, is_active=True
    )


def period(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except (ValueError, TypeError) as exc:
        raise ValidationError("请输入完整业务日期。") from exc


def positive(value):
    value = str(value).strip()
    if not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 15 or int(value) < 1:
        raise ValidationError("员工编号与外部名次须为正整数。")
    return int(value)


def measured(value):
    if value is None or value == "":
        return None
    text = str(value).strip()
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValidationError("指标值应为数值或留空。") from exc
    if (
        not amount.is_finite()
        or len(text) > 32
        or abs(amount.adjusted()) > 15
        or amount.as_tuple().exponent < -8
    ):
        raise ValidationError("指标值精度超出范围。")
    return format(amount, "f")


def parse_file(upload):
    """限定单表、字段与大小，未提供的指标值保留空值，原文件中的并列名次不重新计算。"""
    name = filename(upload.name)
    if not 0 < upload.size <= MAX_BYTES or not name.lower().endswith((".csv", ".xlsx")):
        raise ValidationError("请选择 1 MiB 以内的 CSV 或 XLSX。")
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) != upload.size:
        raise ValidationError("请重新选择原文件。")
    validate_content(name, raw)
    book = None
    try:
        if name.lower().endswith(".csv"):
            rows = csv.reader(StringIO(raw.decode("utf-8-sig")), strict=True)
        else:
            book = load_workbook(BytesIO(raw), read_only=True, data_only=False)
            if len(book.worksheets) != 1:
                raise ValidationError("外部排行工作簿必须只含一张表。")
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = sheet.iter_rows(values_only=True)
        ordered = []
        for i, cells in enumerate(islice(rows, MAX_ROWS + 2)):
            if i > MAX_ROWS:
                raise ValidationError("每份榜单最多 500 行。")
            values = list(cells)
            if i == 0:
                header = [str(v or "").strip() for v in values]
                if header not in (["员工编号", "外部名次"], ["员工编号", "外部名次", "指标值"]):
                    raise ValidationError("表头应为员工编号、外部名次、可选的指标值。")
                width = len(header)
            elif any(v not in (None, "") for v in values):
                if not 2 <= len(values) <= width:
                    raise ValidationError("请核对文件列数。")
                ordered.append(
                    {
                        "employee_id": positive(values[0]),
                        "rank": positive(values[1]),
                        "value": measured(values[2]) if len(values) == 3 else None,
                    }
                )
        if not ordered or len({r["employee_id"] for r in ordered}) != len(ordered):
            raise ValidationError("至少需一名主播，员工编号不可重复。")
    except (
        UnicodeDecodeError,
        csv.Error,
        BadZipFile,
        InvalidFileException,
        KeyError,
        ValueError,
        OSError,
        SyntaxError,
    ) as exc:
        raise ValidationError("无法识别榜单原件，请检查格式。") from exc
    finally:
        if book:
            book.close()
    return name, raw, sorted(ordered, key=lambda r: (r["rank"], r["employee_id"]))


def sources_for(policy, project_id, start, end):
    """先在项目、成员来源各自的授权范围内验证编号，不接受客户端指定归属部门。"""
    policy.require_query_fields("pm.project", "view", ("id", "name"))
    policy.require_query_fields(
        "pm.member", "view", ("project_id", "employee_id", "role_code", "valid_from", "valid_to")
    )
    project = policy.scope("pm.project", "view").filter(Project.objects.all()).filter(pk=project_id).first()
    if project is None:
        raise PolicyDenied()
    target = policy.require_create(RESOURCE, {"ownership": Ownership(department_id=project.department_id)})
    policy.require_write_fields(RESOURCE, "create", target, WRITE)
    if policy.read_fields(RESOURCE, "view", target).get("rankings") != "PLAIN":
        raise PolicyDenied("field")
    members = policy.scope("pm.member", "view").filter(
        ProjectMember.objects.filter(
            project=project, role_code="HOST", status_code="CONFIRMED", valid_from__lte=end
        ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start))
    )
    return project, members


def ingest(actor, params, upload, *, confirm=False):
    """预检签名绑定发起人、输入和原版次，确认时复核来源成员及权限。重送同一输入不会增加版本。"""
    name, raw, rankings = parse_file(upload)
    start, end = period(params["period_start"]), period(params["period_end"])
    metric, reason = params["metric"].strip(), params.get("reason", "").strip()
    if start > end or not 1 <= len(metric) <= 64 or len(reason) > 255:
        raise ValidationError("请核对期间、指标名称与换版说明。")
    group = dict(
        project_id=positive(params["project_id"]),
        source_code=params["source_code"],
        metric=metric,
        period_start=start,
        period_end=end,
    )
    digest = sha256(raw).hexdigest()
    signed = [
        actor.pk,
        group["project_id"],
        group["source_code"],
        metric,
        str(start),
        str(end),
        name,
        digest,
        reason,
    ]
    with control_transaction():
        policy = for_user(actor)
        policy.require_query_fields(RESOURCE, "view", GROUP + ("revision_no",))
        project, members = sources_for(policy, group["project_id"], start, end)
        ids = {r["employee_id"] for r in rankings}
        if ids != set(members.filter(employee_id__in=ids).values_list("employee_id", flat=True)):
            raise ValidationError("文件含本项目期间未匹配的主播编号。")
        source = available_sources().filter(code=group["source_code"]).first()
        if source is None:
            raise ValidationError("请选择已启用的数据系统来源。")
        last = ExternalHostRank.objects.filter(**group).order_by("-revision_no").first()
        if last is not None:
            policy.require_object(RESOURCE, "view", last)
            policy.require_write_fields(RESOURCE, "create", last, WRITE)
        prior = last.revision_no if last else 0
        same = bool(last and last.sha256 == digest and last.filename == name and last.reason == reason)
        if last and not same and not reason:
            raise ValidationError("更正已有榜单需要填写换版依据。")
        if not confirm:
            token = signing.dumps([signed, prior], salt=SALT)
            return {"rows": rankings, "revision": prior if same else prior + 1, "same": same, "token": token}
        try:
            original, expected = signing.loads(params["token"], salt=SALT, max_age=1800)
        except signing.BadSignature as exc:
            raise ValidationError("预检已过期，请重新预检。") from exc
        if original != signed or (not same and expected != prior):
            raise ValidationError("榜单文件或已有版本已变化，请重新预检。")
        if same:
            return {"id": last.pk, "revision": prior, "created": False}
        row = ExternalHostRank.objects.create(
            **group,
            project_name=project.name,
            department_id=last.department_id if last else project.department_id,
            source_name=source.name,
            revision_no=prior + 1,
            supersedes=last,
            filename=name,
            sha256=digest,
            content=raw,
            rankings=rankings,
            reason=reason,
            confirmed_by=actor,
        )
        record_change(actor=actor, action="policy.write", target=row, resource=RESOURCE + ".action.create")
        return {"id": row.pk, "revision": row.revision_no, "created": True}
