"""标准模板或显式列映射的月度出勤预检和原子登记。"""

from collections import Counter
import csv
from hashlib import sha256
from io import StringIO
import json
import re

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.hr.models import AttendanceMonth, Employee, Employment, RecordStatus
from apps.hr.services.attendance import AttendanceSource, _month, _prepare_attendance_month, _source, record_attendance_month
from kit.csv_mapping import inspect_source_columns, read_mapped_csv
from kit.workbook_import import read_workbook_rows


ATTENDANCE_IMPORT_COLUMNS = (
    "employee_no", "period_month", "source_line_key", "unit_code", "required_units", "credited_units", "rest_units",
)
MAX_ROWS = 200
MAX_CSV_BYTES = 48 * 1024
DECIMAL_TEXT = re.compile(r"\d+(?:\.\d+)?")
REQUIRED_MAPPED_COLUMNS = {"employee_no", "source_line_key"}
FIXED_MAPPED_COLUMNS = {"period_month", "unit_code"}


class _RejectedRow(Exception):
    """提交中发现并发冲突时，退出批次事务再返回失败行。"""

    def __init__(self, line, error):
        self.line = line
        self.error = error


def _file_rows(csv_text):
    if not isinstance(csv_text, str) or not csv_text.strip():
        return [], "请选择不超过 48 KiB 的 UTF-8 CSV 文件。"
    try:
        size = len(csv_text.encode("utf-8"))
    except UnicodeEncodeError:
        return [], "文件含无效字符，请以 UTF-8 CSV 重新保存。"
    if size > MAX_CSV_BYTES:
        return [], "请选择不超过 48 KiB 的 UTF-8 CSV 文件。"
    if "\x00" in csv_text:
        return [], "文件含无效字符，请以 UTF-8 CSV 重新保存。"
    reader = csv.reader(StringIO(csv_text.removeprefix("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        if tuple(next(reader, ())) != ATTENDANCE_IMPORT_COLUMNS:
            return [], "CSV 列名或顺序与 MBOSS 标准模板不一致。"
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not any(value.strip() for value in row):
                continue
            rows.append((line, [value.strip() for value in row]))
            if len(rows) > MAX_ROWS:
                return [], "每批最多导入 200 条出勤，请拆分文件。"
    except csv.Error:
        return [], f"第 {reader.line_num or 1} 行 CSV 格式无效。"
    return (rows, None) if rows else ([], "文件中没有出勤记录。")


def inspect_attendance_import_columns(csv_text):
    """只读取外部表头的位置和标签，供操作者明确选择来源列。"""
    return inspect_source_columns(csv_text, max_bytes=MAX_CSV_BYTES)


def _mapped_file_rows(csv_text, column_mapping, month, workbook):
    if not isinstance(column_mapping, dict):
        return [], "请提供有效的出勤列映射。", None
    period = column_mapping.get("period_month")
    if isinstance(period, dict) and "value" in period and period["value"] != month.isoformat():
        return [], "固定归属月须与本次导入月份一致。", None
    mapping = {"period_month": {"value": month.isoformat()}, **column_mapping}
    options = {"columns": ATTENDANCE_IMPORT_COLUMNS, "mapping": mapping, "required": REQUIRED_MAPPED_COLUMNS,
               "fixed": FIXED_MAPPED_COLUMNS, "max_rows": MAX_ROWS}
    source_binding = csv_text
    try:
        if workbook is not None:
            rows, source_binding = read_workbook_rows(workbook, **options)
        else:
            rows = read_mapped_csv(csv_text, max_bytes=MAX_CSV_BYTES, **options)
    except ValidationError as error:
        return [], " ".join(error.messages), None
    return [(line, None if values is None else [value.strip() for value in values]) for line, values in rows], None, source_binding


def _parse_row(values, month):
    if len(values) != len(ATTENDANCE_IMPORT_COLUMNS):
        raise ValidationError("列数与标准模板不一致。")
    values = dict(zip(ATTENDANCE_IMPORT_COLUMNS, values))
    if any("\r" in value or "\n" in value for value in values.values()):
        raise ValidationError("一个单元格内不得包含换行。")
    if not values["employee_no"] or len(values["employee_no"]) > 128:
        raise ValidationError("请填写有效的任用工号。")
    if values["period_month"] != month.isoformat():
        raise ValidationError("归属月须为 YYYY-MM-01，且与本次导入月份一致。")
    if not values["source_line_key"] or len(values["source_line_key"]) > 64:
        raise ValidationError("请填写不超过 64 字的稳定来源行标识。")
    values["unit_code"] = values["unit_code"].upper() or AttendanceMonth.Unit.UNRESOLVED
    if values["unit_code"] not in AttendanceMonth.Unit.values:
        raise ValidationError("出勤单位须为 DAY、HOUR、SESSION 或 UNRESOLVED。")
    for field, label in (("required_units", "应出勤"), ("credited_units", "计薪出勤"), ("rest_units", "休息量")):
        if values[field] and (len(values[field]) > 32 or DECIMAL_TEXT.fullmatch(values[field]) is None):
            raise ValidationError(f"{label}须为明确的非负十进制数或留空。")
        values[field] = values[field] or None
    return values


def _parsed_rows(rows, month):
    parsed = []
    for line, values in rows:
        result = {"line": line, "employee_no": values[0][:128] if values else None}
        if values is None:
            result.update(status="ERROR", messages=["列数与源文件表头不一致。"])
            parsed.append((result, None))
            continue
        try:
            row = _parse_row(values, month)
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
            row = None
        parsed.append((result, row))
    return parsed


def _source_details(period_month, source_record_key, source_version_key, source_reference, csv_text, column_mapping, workbook):
    month = _month(period_month)
    source = _source(AttendanceSource("IMPORT", source_record_key, source_version_key, reference=source_reference), month=True)
    if workbook is not None and (csv_text is not None or column_mapping is None):
        raise ValidationError("工作簿导入须明确选择工作表、表头及列映射。")
    if column_mapping is None:
        rows, file_error = _file_rows(csv_text)
        token_inputs = ["mboss-attendance-csv-v1", month.isoformat(), source, csv_text]
    else:
        rows, file_error, source_binding = _mapped_file_rows(csv_text, column_mapping, month, workbook)
        version = "mboss-attendance-mapped-xlsx-v1" if workbook is not None else "mboss-attendance-mapped-csv-v1"
        token_inputs = [version, month.isoformat(), source, source_binding, column_mapping]
    token = None
    if not file_error:
        token = sha256(json.dumps(token_inputs, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
    return month, source, rows, file_error, token


def _jobs(parsed):
    numbers = {row["employee_no"] for _, row in parsed if row is not None}
    return Employment.objects.filter(employee_no__in=numbers, status_code=RecordStatus.CONFIRMED).in_bulk(field_name="employee_no")


def _validate(parsed, jobs, month, source, *, mapped):
    line_counts = Counter(row["source_line_key"].casefold() for _, row in parsed if row is not None)
    employee_counts = Counter(row["employee_no"].casefold() for _, row in parsed if row is not None)
    prepared = []
    results = []
    for result, row in parsed:
        results.append(result)
        if row is None:
            continue
        try:
            number = row["employee_no"]
            line_key = row["source_line_key"]
            if line_counts[line_key.casefold()] > 1:
                raise ValidationError("文件内的来源行标识重复。")
            if employee_counts[number.casefold()] > 1:
                raise ValidationError("同一任用在本月文件内只能出现一条汇总。")
            job = jobs.get(number)
            if job is None:
                raise ValidationError("未找到该精确工号对应的已确认任用。")
            params = {
                "employee_id": job.employee_id, "employment_id": job.pk, "period_month": month,
                "source": AttendanceSource(
                    "IMPORT", source["source_record_key"], source["source_version_key"], line_key, source["source_reference"],
                ),
                "unit_code": row["unit_code"], "required_units": row["required_units"],
                "credited_units": row["credited_units"], "rest_units": row["rest_units"],
            }
            record, _, _, replayed = _prepare_attendance_month(**params)
            result.update(status="REUSE" if replayed else "READY", status_code=record.status_code, messages=[])
            if mapped:
                result["mapped_values"] = {field: params[field] for field in ("unit_code", "required_units", "credited_units", "rest_units")}
            prepared.append((result, params))
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
    return results, prepared


def _report(rows=(), *, token=None, file_error=None, committed=False):
    ready = not file_error and bool(rows) and all(row["status"] != "ERROR" for row in rows)
    return {"ok": ready, "rows": list(rows), "preview_token": token if ready else None,
            "file_error": file_error, "committed": committed}


def preflight_attendance_import(*, period_month, source_record_key, source_version_key, csv_text=None, source_reference=None,
                                column_mapping=None, workbook=None):
    """按标准模板或显式映射逐行验证，只读查询任用和来源版本。"""
    month, source, rows, file_error, token = _source_details(
        period_month, source_record_key, source_version_key, source_reference, csv_text, column_mapping, workbook,
    )
    if file_error:
        return _report(file_error=file_error)
    parsed = _parsed_rows(rows, month)
    results, _ = _validate(parsed, _jobs(parsed), month, source, mapped=column_mapping is not None)
    return _report(results, token=token)


def commit_attendance_import(*, period_month, source_record_key, source_version_key, preview_token, csv_text=None,
                             source_reference=None, column_mapping=None, workbook=None, actor_id=None):
    """重新核对同一预检内容，整批登记为草稿、待补齐或原版本复用。"""
    month, source, rows, file_error, token = _source_details(
        period_month, source_record_key, source_version_key, source_reference, csv_text, column_mapping, workbook,
    )
    if file_error:
        return _report(file_error=file_error)
    if token != preview_token:
        return _report(file_error="导入内容已变化，请重新预检后提交。")
    parsed = _parsed_rows(rows, month)
    results = []
    try:
        with transaction.atomic():
            jobs = _jobs(parsed)
            employee_ids = {job.employee_id for job in jobs.values()}
            list(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk").values_list("pk", flat=True))
            results, prepared = _validate(parsed, jobs, month, source, mapped=column_mapping is not None)
            report = _report(results, token=token)
            if not report["ok"]:
                return report
            for result, params in prepared:
                try:
                    record = record_attendance_month(**params, actor_id=actor_id)
                except ValidationError as error:
                    raise _RejectedRow(result["line"], error) from error
                result.update(record_id=record.pk, status_code=record.status_code)
            return _report(results, token=token, committed=True)
    except _RejectedRow as error:
        for result in results:
            result.pop("record_id", None)
            if result["line"] == error.line:
                result.pop("mapped_values", None)
                result.update(status="ERROR", messages=error.error.messages)
        return _report(results)
