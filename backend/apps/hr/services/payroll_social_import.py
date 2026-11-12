"""预检及批量登记已有社保账单的员工月合计。"""

import csv
import json
import re
from collections import Counter
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.hr.models import Employee
from apps.hr.services.payroll_inputs import _month, _prepare_social_input, _save_prepared_social_input, _text
from kit.csv_mapping import _source_reader
from kit.money import fmt


SOCIAL_IMPORT_COLUMNS = (
    "employee_id", "source_line_key", "personal_amount", "employer_amount", "supersedes_social_input_id", "correction_reason",
)
MAX_CSV_BYTES = 48 * 1024
MAX_ROWS = 200
_ID_TEXT = re.compile(r"[1-9][0-9]{0,18}")
_AMOUNT_TEXT = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,2})?")


class _RejectedRow(Exception):
    """提交中发现并发冲突时退出整批，并定位原文件行。"""

    def __init__(self, result, error):
        self.result = result
        self.error = error


def _csv_id(value, label):
    if not _ID_TEXT.fullmatch(value) or int(value) >= 2**63:
        raise ValidationError(f"请填写有效的{label} ID。")
    return int(value)


def _file_metadata(value, field, maximum):
    value = _text(value, field, maximum)
    if any(ord(character) < 32 or 0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValidationError("来源单据编号、版本或账单依据含无效字符。")
    return value


def _file_rows(csv_text):
    reader, header = _source_reader(csv_text, MAX_CSV_BYTES)
    if tuple(header) != SOCIAL_IMPORT_COLUMNS:
        raise ValidationError("CSV 列名或顺序与 MBOSS 社保账单合计模板不一致。")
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
            raise ValidationError("每批最多导入 200 条社保账单，请拆分文件。")
        rows.append((line, [cell.strip() for cell in cells]))
    if not rows:
        raise ValidationError("文件中没有社保账单记录。")
    return rows


def _parse_row(cells, result):
    if len(cells) != len(SOCIAL_IMPORT_COLUMNS):
        raise ValidationError("列数与社保账单合计模板不一致。")
    employee_id, line_key, personal, employer, prior, reason = cells
    result["employee_id"] = _csv_id(employee_id, "稳定员工")
    if not line_key or len(line_key) > 64 or any(character in line_key for character in "\r\n\t"):
        raise ValidationError("请填写不超过 64 字的稳定来源行标识。")
    result["source_line_key"] = line_key
    for amount, label in ((personal, "个人"), (employer, "单位")):
        if amount and not _AMOUNT_TEXT.fullmatch(amount):
            raise ValidationError(f"{label}缴费金额须为非负金额，最多两位小数。确认零时填写 0，未知时留空。")
    if bool(prior) != bool(reason) or len(reason) > 4000:
        raise ValidationError("更正须同时填写前版社保账单 ID 和不超过 4000 字的更正原因。")
    return {
        "personal_amount": personal or None,
        "employer_amount": employer or None,
        "supersedes_id": _csv_id(prior, "前版社保账单") if prior else None,
        "change_reason": reason or None,
    }


def _parsed_rows(raw_rows):
    parsed = []
    for line, cells in raw_rows:
        result = {"line": line, "employee_id": None, "source_line_key": None, "messages": []}
        try:
            params = _parse_row(cells, result)
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
            params = None
        parsed.append((result, params))
    return parsed


def _validate_rows(parsed, scope):
    employee_ids = Counter(result["employee_id"] for result, params in parsed if params is not None)
    line_keys = Counter(result["source_line_key"].casefold() for result, params in parsed if params is not None)
    prepared = []
    for result, params in parsed:
        if params is None:
            continue
        employee_id, line_key = result["employee_id"], result["source_line_key"]
        try:
            if employee_ids[employee_id] > 1 or line_keys[line_key.casefold()] > 1:
                raise ValidationError("同一员工在文件中只能出现一次，且来源行标识须唯一。")
            record = _prepare_social_input(employee_id=employee_id, source_line_key=line_key, **scope, **params)
            totals = record.totals
            result.update(
                status="REUSE" if record.existing is not None else "READY",
                status_code=record.status_code,
                personal_amount=fmt(totals.personal_amount) if totals.personal_amount is not None else None,
                employer_amount=fmt(totals.employer_amount) if totals.employer_amount is not None else None,
            )
            prepared.append((result, record))
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
    return prepared


def _report(parsed=(), *, token=None, file_error=None, committed=False):
    rows = [result for result, _ in parsed]
    ok = not file_error and bool(rows) and all(row["status"] != "ERROR" for row in rows)
    return {"ok": ok, "rows": rows, "preview_token": token if ok else None, "file_error": file_error, "committed": committed}


def _prepare_import(period_month, source_record_key, source_version_key, source_reference, csv_text):
    _month(period_month)
    scope = {
        "period_month": period_month,
        "source_system_code": "IMPORT",
        "source_record_key": _file_metadata(source_record_key, "source_record_key", 128),
        "source_version_key": _file_metadata(source_version_key, "source_version_key", 64),
        "source_reference": _file_metadata(source_reference, "source_reference", 255),
    }
    rows = _parsed_rows(_file_rows(csv_text))
    payload = ["mboss-social-totals-csv-v1", {**scope, "period_month": period_month.isoformat()}, csv_text]
    token = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
    return rows, scope, token


def preflight_social_import(*, period_month, source_record_key, source_version_key, source_reference, csv_text):
    """只读核对稳定员工标识、账单金额和已有来源版本。"""
    try:
        parsed, scope, token = _prepare_import(period_month, source_record_key, source_version_key, source_reference, csv_text)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    _validate_rows(parsed, scope)
    return _report(parsed, token=token)


def commit_social_import(*, period_month, source_record_key, source_version_key, source_reference, csv_text, preview_token, actor_id=None):
    """锁定员工后重验整批，登记待人工确认的账单或复用原记录。"""
    try:
        parsed, scope, token = _prepare_import(period_month, source_record_key, source_version_key, source_reference, csv_text)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    if token != preview_token:
        return _report(file_error="导入内容已变化，请重新预检后提交。")
    try:
        with transaction.atomic():
            # 账单写入及确认均先锁员工。多员工批量保持主键顺序。
            ids = {result["employee_id"] for result, params in parsed if params is not None}
            list(Employee.objects.select_for_update().filter(pk__in=ids).order_by("pk").values_list("pk", flat=True))
            prepared = _validate_rows(parsed, scope)
            report = _report(parsed, token=token)
            if not report["ok"]:
                return report
            for result, record in prepared:
                try:
                    result["social_input_id"] = _save_prepared_social_input(record, actor_id=actor_id).pk
                except ValidationError as error:
                    raise _RejectedRow(result, error) from error
            return _report(parsed, token=token, committed=True)
    except _RejectedRow as error:
        for result, _ in parsed:
            result.pop("social_input_id", None)
        for field in ("status_code", "personal_amount", "employer_amount"):
            error.result.pop(field, None)
        error.result.update(status="ERROR", messages=error.error.messages)
        return _report(parsed)
