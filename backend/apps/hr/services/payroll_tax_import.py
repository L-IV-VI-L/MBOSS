"""按精确工资批次版本预检及登记财务已确认的税额 CSV。"""

import csv
import re
from collections import Counter

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.hr.models import PayrollBatch, PayrollRecord, RecordStatus
from apps.hr.services.payroll import FeedbackSource, _digest, _prepare_tax_feedback, _save_feedback, _source, _text
from kit.csv_mapping import _source_reader


TAX_IMPORT_COLUMNS = (
    "payroll_record_id", "gross_fingerprint", "source_line_key", "tax_amount", "supersedes_tax_id", "correction_reason",
)
MAX_CSV_BYTES = 48 * 1024
MAX_ROWS = 200
_ID_TEXT = re.compile(r"[1-9][0-9]{0,18}")
_MONEY_TEXT = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,2})?")
_FINGERPRINT_TEXT = re.compile(r"[a-f0-9]{64}")


class _RejectedRow(Exception):
    """并发来源冲突时退出事务，保留可核对的错误行。"""

    def __init__(self, result, error):
        self.result = result
        self.error = error


def _csv_id(value, label):
    if not _ID_TEXT.fullmatch(value) or int(value) >= 2**63:
        raise ValidationError(f"请填写有效的{label} ID。")
    return int(value)


def _file_rows(csv_text):
    reader, header = _source_reader(csv_text, MAX_CSV_BYTES)
    if tuple(header) != TAX_IMPORT_COLUMNS:
        raise ValidationError("CSV 列名或顺序与 MBOSS 财务税额标准模板不一致。")
    rows = []
    while True:
        line = reader.line_num + 1
        try:
            cells = next(reader, None)
        except csv.Error as error:
            raise ValidationError(f"第 {line} 行 CSV 格式无效。") from error
        if cells is None:
            break
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) >= MAX_ROWS:
            raise ValidationError("每批最多导入 200 条税额，请拆分文件。")
        rows.append((line, [cell.strip() for cell in cells]))
    if not rows:
        raise ValidationError("文件中没有税额反馈记录。")
    return rows


def _parse_row(cells, result):
    if len(cells) != len(TAX_IMPORT_COLUMNS):
        raise ValidationError("列数与财务税额标准模板不一致。")
    payroll_id, fingerprint, line_key, tax_amount, prior, reason = cells
    result["payroll_record_id"] = _csv_id(payroll_id, "工资记录")
    if not line_key or len(line_key) > 64 or any(character in line_key for character in "\r\n\t"):
        raise ValidationError("请填写不超过 64 字的稳定来源行标识。")
    result["source_line_key"] = line_key
    if not _FINGERPRINT_TEXT.fullmatch(fingerprint):
        raise ValidationError("请填写本版工资的完整应发指纹。")
    if not _MONEY_TEXT.fullmatch(tax_amount):
        raise ValidationError("财务确认税额须明确填写非负金额，最多两位小数。确认零时填写 0。")
    if bool(prior) != bool(reason) or len(reason) > 2000:
        raise ValidationError("更正须同时填写原税额记录 ID 和不超过 2000 字的更正原因。")
    return {"gross_fingerprint": fingerprint, "tax_amount": tax_amount,
            "supersedes_id": _csv_id(prior, "原税额记录") if prior else None, "correction_reason": reason}


def _parsed_rows(raw_rows):
    parsed = []
    for line, cells in raw_rows:
        result = {"line": line, "payroll_record_id": None, "source_line_key": None, "messages": []}
        try:
            params = _parse_row(cells, result)
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
            params = None
        parsed.append((result, params))
    return parsed


def _validate_rows(parsed, batch, source, *, actor_id=None, lock=False):
    ids = Counter(result["payroll_record_id"] for result, params in parsed if params is not None)
    line_keys = Counter(result["source_line_key"].casefold() for result, params in parsed if params is not None)
    records = PayrollRecord.objects.filter(batch=batch, pk__in=ids).exclude(status_code=RecordStatus.VOID).order_by("pk")
    if lock:
        records = records.select_for_update()
    by_id = {record.pk: record for record in records}
    prepared = []
    for result, params in parsed:
        if params is None:
            continue
        record_id, line_key = result["payroll_record_id"], result["source_line_key"]
        try:
            if ids[record_id] > 1 or line_keys[line_key.casefold()] > 1:
                raise ValidationError("文件内每份工资只能出现一次，且来源行标识须唯一。")
            record = by_id.get(record_id)
            if record is None:
                raise ValidationError("该工资记录不属于所选有效批次版本。")
            row_source = FeedbackSource("FINANCE", source.record, source.version, line_key, source.reference)
            row, payload, replayed = _prepare_tax_feedback(record, source=row_source, actor_id=actor_id, **params)
            result.update(status="REUSE" if replayed else "READY", tax_amount=payload["tax_amount"])
            prepared.append((result, row, payload, replayed))
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
    return prepared


def _report(parsed=(), *, token=None, file_error=None, committed=False):
    rows = [result for result, _ in parsed]
    ok = not file_error and bool(rows) and all(row["status"] != "ERROR" for row in rows)
    return {"ok": ok, "rows": rows, "preview_token": token if ok else None, "file_error": file_error, "committed": committed}


def _prepare_import(batch_id, source_record_key, source_version_key, source_reference, csv_text):
    if type(batch_id) is not int or not 1 <= batch_id < 2**63:
        raise ValidationError({"batch_id": "请选择有效的工资批次版本。"})
    origin = _source(FeedbackSource("FINANCE", source_record_key, source_version_key))
    reference = _text(source_reference, "来源说明", 255) if source_reference is not None else None
    source = FeedbackSource("FINANCE", origin["source_record_key"], origin["source_version_key"], reference=reference)
    parsed = _parsed_rows(_file_rows(csv_text))
    token = _digest(["mboss-payroll-tax-csv-v1", batch_id, origin, reference, csv_text])
    return parsed, source, token


def preflight_payroll_tax_import(*, batch_id, source_record_key, source_version_key, csv_text, source_reference=None):
    """只读预检文件、工资归属、冻结指纹及既有反馈版本。"""
    try:
        parsed, source, token = _prepare_import(batch_id, source_record_key, source_version_key, source_reference, csv_text)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    batch = PayrollBatch.objects.filter(pk=batch_id).exclude(status_code=RecordStatus.VOID).first()
    if batch is None:
        return _report(file_error="所选工资批次版本不存在或已作废。")
    _validate_rows(parsed, batch, source)
    return _report(parsed, token=token)


def commit_payroll_tax_import(*, batch_id, source_record_key, source_version_key, csv_text, preview_token,
                              source_reference=None, actor_id=None):
    """重新核对后整批登记已确认财务税额，重送保留原记录。"""
    try:
        parsed, source, token = _prepare_import(batch_id, source_record_key, source_version_key, source_reference, csv_text)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    if token != preview_token:
        return _report(file_error="导入内容已变化，请重新预检后提交。")
    try:
        with transaction.atomic():
            # 与单条财务反馈一致，先锁批次，再按工资结果主键取锁。
            batch = PayrollBatch.objects.select_for_update().filter(pk=batch_id).exclude(status_code=RecordStatus.VOID).first()
            if batch is None:
                return _report(file_error="所选工资批次版本不存在或已作废。")
            prepared = _validate_rows(parsed, batch, source, actor_id=actor_id, lock=True)
            report = _report(parsed, token=token)
            if not report["ok"]:
                return report
            for result, row, payload, replayed in prepared:
                try:
                    result["tax_input_id"] = _save_feedback(row, payload, replayed).pk
                except ValidationError as error:
                    raise _RejectedRow(result, error) from error
            return _report(parsed, token=token, committed=True)
    except _RejectedRow as error:
        for result, _ in parsed:
            result.pop("tax_input_id", None)
        error.result.pop("tax_amount", None)
        error.result.update(status="ERROR", messages=error.error.messages)
        return _report(parsed)
