"""预检标准 CSV 或显式映射的来源表，按来源原子登记经营读数。"""

import csv
import io
import json
import re
from datetime import UTC, date, datetime
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.core.signing import Signer
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.pm.metrics_models import MetricCapture
from apps.pm.models import ConfirmationStatus, LiveParticipant, LiveSession
from apps.pm.services.metrics import record_metric_capture
from apps.pm.services.operations import _project_lock, _required_text
from kit.csv_mapping import inspect_source_columns, read_mapped_csv
from kit.workbook_import import read_workbook_rows


COLUMNS = (
    "session_id", "live_participant_id", "reading_kind_code", "source_record_key",
    "source_version_key", "source_line_key", "captured_at", "coverage_start_at", "coverage_end_at",
    "series_key", "gmv", "gsv", "ad_spend",
)
ROOM_DAY = MetricCapture.Scope.ROOM_DAY
ROOM_DAY_COLUMNS = ("project_room_id", "business_date", *COLUMNS[2:])
CSV_VERSION = "mboss-capture-csv-v1"
SOURCE_SYSTEM = "STANDARD_CSV"
MAX_ROWS = 100
MAX_BYTES = 24 * 1024
LOCAL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?")
DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
SOURCE_LIMITS = {"source_record_key": 128, "source_version_key": 64, "source_line_key": 64}
AMOUNT_FIELDS = ("gmv", "gsv", "ad_spend")
REQUIRED_MAPPING_FIELDS = frozenset({"session_id", "reading_kind_code", "source_record_key", "source_version_key", "captured_at"})
FIXED_MAPPING_FIELDS = REQUIRED_MAPPING_FIELDS | {"live_participant_id", "coverage_start_at", "coverage_end_at", "series_key"}
ROOM_DAY_MAPPING_FIELDS = {"project_room_id", "business_date"}


def _columns_for_scope(scope_code):
    if scope_code in (None, MetricCapture.Scope.SESSION):
        return COLUMNS
    if scope_code == ROOM_DAY:
        return ROOM_DAY_COLUMNS
    raise ValidationError({"scope_code": "请选择场次或直播间业务日读数。"})


def capture_import_template(*, scope_code=None):
    """返回预检和导入共用的固定模板及容量。"""
    return {"csv": ",".join(_columns_for_scope(scope_code)) + "\r\n", "max_rows": MAX_ROWS, "max_bytes": MAX_BYTES}


def capture_import_columns(content):
    """按原始列位置读取标题，保持重名列可区分。"""
    return {"columns": inspect_source_columns(content, max_bytes=MAX_BYTES)}


def _read_rows(content, columns):
    if not isinstance(content, str):
        return [], ["请提供 UTF-8 CSV 文本。"]
    try:
        size = len(content.encode("utf-8"))
    except UnicodeError:
        return [], ["文件含无效的 UTF-8 字符。"]
    if size > MAX_BYTES:
        return [], [f"CSV 文件须在 {MAX_BYTES // 1024} KiB 以内。"]
    if any(ord(character) < 32 and character not in "\r\n\t" for character in content):
        return [], ["CSV 含无效的控制字符。"]
    reader = csv.reader(io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        header = next(reader, ())
    except csv.Error:
        return [], ["表头的 CSV 引号格式有误。"]
    if tuple(header) != columns:
        return [], ["表头与模板不符，请保留全部列及原始顺序。"]
    rows = []
    while True:
        line = reader.line_num + 1
        try:
            cells = next(reader, None)
        except csv.Error:
            return rows, [f"第 {line} 行的 CSV 引号格式有误。"]
        if cells is None:
            break
        if not cells:
            continue
        if len(rows) == MAX_ROWS:
            return rows, [f"每次最多导入 {MAX_ROWS} 条读数。"]
        rows.append((line, cells))
    return rows, [] if rows else ["模板只有表头，请填写至少一条读数。"]


def _identifier(value, field):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 2**63 - 1:
        raise ValidationError({field: "请填写页面提供的数字编号。"})
    return int(value)


def _local_datetime(value, field, *, mapped=False):
    # 原表常以一个空格分隔日期及本地钟点，投影原值仍保留该空格。
    if mapped and value[10:11] == " ":
        value = value[:10] + "T" + value[11:]
    if LOCAL_TIME.fullmatch(value):
        try:
            parsed = timezone.make_aware(datetime.fromisoformat(value), timezone.get_default_timezone())
            if parsed.astimezone(UTC).year >= 1000:
                return parsed
        except (ValueError, OverflowError):
            pass
    raise ValidationError({field: "请填写有效的北京时间，如 2026-11-12T22:00:00。"})


def _amount(value, field):
    if value and (len(value) > 24 or not DECIMAL.fullmatch(value)):
        raise ValidationError({field: "请填写十进制原值，留空表示缺失。"})
    return value or None


def _session_scope(project_id, row):
    session_id = _identifier(row["session_id"], "session_id")
    # 按物理主键核对原范围，允许已保存的历史导入按原内容重放。新增来源由登记服务重查当前事实。
    session = LiveSession.objects.filter(
        pk=session_id, project_room__project_id=project_id, status_code=ConfirmationStatus.CONFIRMED,
    ).first()
    if session is None:
        raise ValidationError({"session_id": "请选择所选品牌项目已确认的实播场次。"})
    participant = None
    if row["live_participant_id"]:
        participant_id = _identifier(row["live_participant_id"], "live_participant_id")
        participant = LiveParticipant.objects.filter(
            pk=participant_id, session=session, status_code=ConfirmationStatus.CONFIRMED,
        ).first()
        if participant is None:
            raise ValidationError({"live_participant_id": "请选择该实播场次已确认的实际参与段。"})
    return session, participant


def _room_day_scope(row):
    room_id = _identifier(row["project_room_id"], "project_room_id")
    raw_day = row["business_date"]
    try:
        day = date.fromisoformat(raw_day)
        if day.isoformat() == raw_day and day.year >= 1000:
            return {"scope_code": ROOM_DAY, "project_room_id": room_id, "business_date": day}
    except ValueError:
        pass
    raise ValidationError({"business_date": "请明确填写业务日，如 2026-11-12。"})


def _session_reading_scope(project_id, row, start, end, captured_at):
    session, participant = _session_scope(project_id, row)
    first = participant.joined_at if participant else session.actual_start_at
    last = participant.left_at if participant else session.actual_end_at
    # 累计来源可从上播前开始累计，端点仍须落入实际场次或参与范围。
    if (row["reading_kind_code"] != MetricCapture.ReadingKind.CUMULATIVE and start is not None and start < first
            or end is not None and (last is None or not first <= end <= last)):
        raise ValidationError("读数覆盖不得超出实播场次或实际参与段。")
    if captured_at < first:
        raise ValidationError({"captured_at": "读取时刻不得早于实际上播或参与开始。"})
    return {
        "project_room_id": session.project_room_id, "session_id": session.pk,
        "live_participant_id": participant.pk if participant else None,
        "scope_code": MetricCapture.Scope.PARTICIPANT if participant else MetricCapture.Scope.SESSION,
    }


def _candidate(project_id, raw, actor_id, *, mapped, room_day):
    row = {field: value.strip() for field, value in raw.items()}
    for field in ("source_record_key", "source_version_key", "source_line_key", "series_key"):
        if any(ord(character) < 32 for character in row[field]):
            raise ValidationError({field: "编号不能包含换行或制表符。"})
    start = _local_datetime(row["coverage_start_at"], "coverage_start_at", mapped=mapped) if row["coverage_start_at"] else None
    end = _local_datetime(row["coverage_end_at"], "coverage_end_at", mapped=mapped) if row["coverage_end_at"] else None
    captured_at = _local_datetime(row["captured_at"], "captured_at", mapped=mapped)
    # 房间日读数可跨午夜或尚未配对场次。登记服务按明确业务日核对品牌关系，区间配对继续单独验证。
    scope = _room_day_scope(row) if room_day else _session_reading_scope(project_id, row, start, end, captured_at)
    return {
        "project_id": project_id, **scope,
        "source_system_code": SOURCE_SYSTEM, "reading_kind_code": row["reading_kind_code"],
        "source_record_key": _required_text(row["source_record_key"], "source_record_key", SOURCE_LIMITS["source_record_key"]),
        "source_version_key": _required_text(row["source_version_key"], "source_version_key", SOURCE_LIMITS["source_version_key"]),
        "source_line_key": _required_text(row["source_line_key"] or "ROOT", "source_line_key", SOURCE_LIMITS["source_line_key"]),
        "captured_at": captured_at, "coverage_start_at": start,
        "coverage_end_at": end, "series_key": row["series_key"] or None,
        **{field: _amount(row[field], field) for field in AMOUNT_FIELDS},
        "raw_payload": raw, "parser_version": CSV_VERSION, "actor_id": actor_id,
    }


def _row_errors(result, failure):
    field_errors = getattr(failure, "message_dict", {"__all__": failure.messages})
    result["errors"] = [
        {"field": field if field != "__all__" else None, "message": message}
        for field, messages in field_errors.items() for message in messages
    ]
    result["outcome"] = "ERROR"


def _mapped_rows(content, column_mapping, workbook, columns):
    required, fixed = REQUIRED_MAPPING_FIELDS, FIXED_MAPPING_FIELDS
    if columns == ROOM_DAY_COLUMNS:
        required = (required - {"session_id"}) | ROOM_DAY_MAPPING_FIELDS
        fixed = (fixed - {"session_id", "live_participant_id"}) | ROOM_DAY_MAPPING_FIELDS
    options = {"columns": columns, "mapping": column_mapping, "required": required, "fixed": fixed, "max_rows": MAX_ROWS}
    try:
        if workbook is not None:
            rows, digest = read_workbook_rows(workbook, **options)
            return rows, [], {"workbook_digest": digest}
        rows = read_mapped_csv(content, max_bytes=MAX_BYTES, **options)
    except ValidationError as failure:
        return [], failure.messages, None
    return rows, [], content


def _prepare(project_id, content, actor_id, column_mapping, workbook, scope_code):
    if workbook is not None and (content is not None or column_mapping is None):
        raise ValidationError("工作簿导入须明确选择工作表、表头及列映射。")
    mapped = column_mapping is not None
    columns = _columns_for_scope(scope_code)
    room_day = columns == ROOM_DAY_COLUMNS
    if mapped:
        rows, errors, token_source = _mapped_rows(content, column_mapping, workbook, columns)
    else:
        rows, errors = _read_rows(content, columns)
        token_source = None
    report = {"rows": [], "errors": errors, "committed": False, "new_count": 0}
    if mapped:
        report["preview_token"] = None
    prepared, seen = [], {}
    for line, cells in rows:
        result = {"line": line, "source_record_key": "", "errors": []}
        report["rows"].append(result)
        try:
            if cells is None:
                raise ValidationError("该行列数与源文件表头不一致，请核对分隔逗号。")
            if len(cells) != len(columns):
                raise ValidationError(f"该行须有 {len(columns)} 列，请核对分隔逗号。")
            raw = dict(zip(columns, cells, strict=True))
            result["source_record_key"] = raw["source_record_key"].strip()[:128]
            candidate = _candidate(project_id, raw, actor_id, mapped=mapped, room_day=room_day)
            identity = (candidate["source_record_key"].casefold(), candidate["source_line_key"].casefold())
            if identity in seen:
                raise ValidationError(f"与第 {seen[identity]} 行使用同一个来源记录及行号。")
            record = record_metric_capture(**candidate, validate_only=True)
            seen[identity] = line
            result.update({
                "outcome": "EXISTING" if record.pk is not None else "NEW",
                "id": record.pk, "status_code": record.status_code,
                "session_id": record.session_id, "live_participant_id": record.live_participant_id,
            })
            if room_day:
                result.update(scope_code=ROOM_DAY, project_room_id=record.project_room_id, business_date=record.business_date.isoformat())
            if mapped:
                result["mapped_values"] = {field: candidate[field] for field in AMOUNT_FIELDS}
            if record.pk is None:
                prepared.append((result, candidate))
        except ValidationError as failure:
            _row_errors(result, failure)
    return report, prepared, token_source


def _import_has_errors(report):
    return bool(report["errors"] or any(row["errors"] for row in report["rows"]))


def _preview_token(project_id, content, column_mapping, scope_code):
    """签名绑定确切原文件、目标品牌和列映射，映射键的显示顺序可变化。"""
    evidence = [project_id, content, column_mapping]
    if scope_code == ROOM_DAY:
        evidence.append(scope_code)
    packed = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    return Signer(salt="mboss.pm.metric_capture_mapping.v1").sign(sha256(packed.encode("utf-8")).hexdigest())


def preflight_capture_import(*, project_id, content=None, column_mapping=None, workbook=None, scope_code=None):
    """逐行校验并预估状态，只读取来源、业务关系及已登记版本。"""
    report, _, token_source = _prepare(project_id, content, None, column_mapping, workbook, scope_code)
    if column_mapping is not None and not _import_has_errors(report):
        report["preview_token"] = _preview_token(project_id, token_source, column_mapping, scope_code)
    return report


@transaction.atomic
def commit_capture_import(*, project_id, content=None, column_mapping=None, workbook=None, preview_token=None, actor_id=None,
                          scope_code=None):
    """提交时重新预检，在同一事务内登记全部有效新来源。"""
    if column_mapping is None and preview_token is not None:
        raise ValidationError("原始列映射提交须提供对应的列映射。")
    _project_lock(project_id)
    report, prepared, token_source = _prepare(project_id, content, actor_id, column_mapping, workbook, scope_code)
    if column_mapping is not None and not report["errors"]:
        expected = _preview_token(project_id, token_source, column_mapping, scope_code)
        if not isinstance(preview_token, str) or not preview_token.isascii() or not constant_time_compare(preview_token, expected):
            report["errors"].append("源文件、列映射或品牌已变化，请重新预检后提交。")
    if _import_has_errors(report):
        return report
    saved = []
    for result, candidate in prepared:
        try:
            record = record_metric_capture(**candidate)
        except (ValidationError, IntegrityError) as failure:
            transaction.set_rollback(True)
            if isinstance(failure, IntegrityError):
                failure = ValidationError("来源已被其他操作更新，请重新预检。")
            _row_errors(result, failure)
            return report
        saved.append((result, record))
    for result, record in saved:
        result.update(id=record.pk, status_code=record.status_code)
    if column_mapping is not None:
        report["preview_token"] = preview_token
    report.update(committed=True, new_count=len(saved))
    return report
