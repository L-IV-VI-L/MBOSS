"""按全历史任用工号预检和登记固定 XLSX 的工资标准草稿。"""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation

from apps.hr.models import Employee, Employment, RecordStatus, WageStandard, WageStandardItem
from apps.hr.services.payroll_inputs import (
    _check_wage_standard_windows, _confirmed_standards, _end_of_employment, _prepare_wage_standard,
    _save_prepared_wage_standard, _text,
)
from kit.workbook_import import MAX_PHYSICAL_ROWS, _cell_text, _nonblank, _open_workbook, _selected_sheet


WAGE_IMPORT_SHEET = "工资标准"
WAGE_IMPORT_COLUMNS = (
    "standard_group_key", "employee_no", "valid_from", "valid_to", "item_code", "item_name", "amount",
    "attendance_policy_code", "supersedes_wage_standard_id", "correction_reason",
)
WAGE_IMPORT_FILENAME = "mboss-wage-standards-v1.xlsx"
MAX_ROWS = 200
_AMOUNT_TEXT = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,2})?")
_ID_TEXT = re.compile(r"[1-9][0-9]{0,18}")


@dataclass(slots=True)
class _WageRow:
    result: dict
    params: dict | None = None
    item: dict | None = None


class _RejectedGroup(Exception):
    def __init__(self, group, messages):
        self.group = group
        self.messages = messages


def build_wage_import_template():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = WAGE_IMPORT_SHEET
    sheet.append(WAGE_IMPORT_COLUMNS)
    sheet.freeze_panes = "A2"
    for header in sheet[1]:
        header.font = Font(bold=True)
    formats = ("@", "@", "yyyy-mm-dd", "yyyy-mm-dd", "@", "@", "0.00", "@", "@", "@")
    for column, width, format_code in zip("ABCDEFGHIJ", (26, 24, 16, 16, 20, 24, 18, 27, 36, 30), formats, strict=True):
        dimension = sheet.column_dimensions[column]
        dimension.width = width
        dimension.number_format = format_code
    policy = DataValidation(
        type="list", formula1='"' + ",".join(WageStandardItem.AttendancePolicy.values) + '"', showErrorMessage=True,
    )
    policy.add(f"H2:H{MAX_ROWS + 1}")
    sheet.add_data_validation(policy)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _clean_text(value, label, maximum, *, optional=False):
    value = _text(value, label, maximum, optional=optional)
    if value and any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValidationError(f"{label}含无效字符。")
    return value


def _date(value, label, *, optional=False):
    if optional and not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise ValidationError(f"{label}须为 YYYY-MM-DD 文本或 Excel 日期单元格。")
    return parsed


def _optional_replacement(raw_id, raw_reason, *, label="前版工资标准 ID"):
    if bool(raw_id) != bool(raw_reason):
        raise ValidationError(f"更正须同时填写{label}和更正原因。")
    if not raw_id:
        return None, None
    if not _ID_TEXT.fullmatch(raw_id) or int(raw_id) >= 2**63:
        raise ValidationError(f"{label}无效。")
    return int(raw_id), _clean_text(raw_reason, "更正原因", 4000)


def _parse_row(line, cells, row):
    group_key = _cell_text(cells[0], line, 1).strip()
    row.result["standard_group_key"] = _clean_text(group_key.upper(), "工资标准组键", 64)
    if any(cell.value is not None and not isinstance(cell.value, str) for cell in cells[:2]):
        raise ValidationError("工资标准组键与任用工号须使用文本单元格，以保留前导零。")
    if any(_nonblank(cell) for cell in cells[len(WAGE_IMPORT_COLUMNS):]):
        raise ValidationError("该行含模板列以外的内容。")
    values = [_cell_text(cell, line, index).strip() for index, cell in enumerate(cells[1:len(WAGE_IMPORT_COLUMNS)], 2)]
    values.extend([""] * (len(WAGE_IMPORT_COLUMNS) - 1 - len(values)))
    employee_no, start, end, item_code, name, amount, policy, supersedes_id, reason = values
    employee_no = _clean_text(employee_no, "任用工号", 128)
    start_date = _date(start, "生效日")
    end_date = _date(end, "截止日", optional=True)
    if end_date is not None and end_date <= start_date:
        raise ValidationError("截止日为排他上限，须晚于生效日。")
    item_code = _clean_text(item_code.upper(), "工资项目编码", 32)
    name = _clean_text(name, "工资项目名称", 64)
    if not _AMOUNT_TEXT.fullmatch(amount):
        raise ValidationError("请填写非负金额，最多两位小数。确认为零时填写 0。")
    if not isinstance(cells[6].value, str) and len(amount.replace(".", "").lstrip("0")) > 15:
        raise ValidationError("超出 Excel 数值精度的金额须以文本单元格填写。")
    if policy.upper() not in WageStandardItem.AttendancePolicy.values:
        raise ValidationError("请选择明确的出勤折算方式 PRORATE、NOT_PRORATE 或 UNRESOLVED。")
    if supersedes_id and not isinstance(cells[8].value, str) and len(supersedes_id) > 15:
        raise ValidationError("超出 Excel 数值精度的前版 ID 须以文本单元格填写。")
    prior, correction = _optional_replacement(supersedes_id, reason)
    row.params = {
        "employee_no": employee_no, "valid_from": start_date, "valid_to": end_date,
        "supersedes_id": prior, "change_reason": correction,
    }
    whole, _, decimal = amount.partition(".")
    normalized_amount = f"{int(whole)}.{decimal.ljust(2, '0')}"
    row.item = {
        "item_code": item_code, "item_name_snapshot": name, "amount": normalized_amount, "attendance_policy_code": policy.upper(),
    }
    row.result.update(
        employee_no=employee_no, valid_from=start, valid_to=end or None, item_code=item_code,
        item_name=name, amount=normalized_amount, attendance_policy_code=policy.upper(),
    )


def _read_workbook(workbook_data):
    with _open_workbook(workbook_data) as (book, content):
        sheet = _selected_sheet(book, WAGE_IMPORT_SHEET, 1)
        if sheet.sheet_state != "visible":
            raise ValidationError("请使用可见的工资标准模板工作表。")
        source_rows = enumerate(sheet.iter_rows(), 1)
        _, header = next(source_rows, (1, ()))
        columns = tuple(_cell_text(cell, 1, index).strip() for index, cell in enumerate(header, 1))
        if columns[:len(WAGE_IMPORT_COLUMNS)] != WAGE_IMPORT_COLUMNS or any(columns[len(WAGE_IMPORT_COLUMNS):]):
            raise ValidationError("第 1 行表头须与 MBOSS 工资标准模板一致。")

        rows = []
        for line, cells in source_rows:
            if line > MAX_PHYSICAL_ROWS + 1:
                raise ValidationError(f"表头后最多检查 {MAX_PHYSICAL_ROWS} 个物理行，请拆分工作表。")
            if not any(_nonblank(cell) for cell in cells):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValidationError(f"每批最多导入 {MAX_ROWS} 条工资标准明细，请拆分工作表。")
            row = _WageRow({"line": line, "standard_group_key": None, "messages": []})
            try:
                _parse_row(line, cells, row)
            except ValidationError as error:
                row.result.update(status="ERROR", messages=error.messages)
            rows.append(row)
        if not rows:
            raise ValidationError("工资标准工作表没有可导入的明细。")
        return rows, sha256(content).hexdigest()


def _report(rows=(), *, token=None, file_error=None, committed=False):
    results = [row.result for row in rows]
    ok = not file_error and bool(results) and all(row["status"] != "ERROR" for row in results)
    return {"ok": ok, "rows": results, "preview_token": token if ok else None, "file_error": file_error, "committed": committed}


def _prepare_file(source_record_key, source_version_key, source_reference, workbook_data):
    scope = {
        "source_system_code": "IMPORT",
        "source_record_key": _clean_text(source_record_key, "来源单据编号", 128),
        "source_version_key": _clean_text(source_version_key, "来源版本编号", 64),
        "source_reference": _clean_text(source_reference, "工资标准依据", 255, optional=True),
    }
    rows, file_digest = _read_workbook(workbook_data)
    payload = ["wage-standard-import-v1", scope, file_digest]
    token = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
    return rows, scope, token


def _employment_by_number(rows):
    numbers = {row.params["employee_no"] for row in rows if row.params is not None}
    return {
        job.employee_no: job
        for job in Employment.objects.filter(employee_no__in=numbers, status_code=RecordStatus.CONFIRMED)
    }


def _update_group(group, **fields):
    for row in group:
        row.result.update(fields)


def _reject_group(group, messages):
    for row in group:
        if row.result.get("status") != "ERROR":
            row.result.update(status="ERROR", messages=messages)


def draft_preview_token(token, draft_ids):
    """将预检时选中的草稿身份纳入凭据，防止确认后以另一种换版语义提交。"""
    if not draft_ids:
        return token
    return sha256(json.dumps([token, sorted(set(draft_ids))]).encode()).hexdigest()


def _prepared_groups(rows, scope, employments, draft_ids):
    groups = defaultdict(list)
    for row in rows:
        if row.result["standard_group_key"] is not None:
            groups[row.result["standard_group_key"]].append(row)
    pending = defaultdict(list)
    for key, group in groups.items():
        try:
            if any(row.params is None for row in group):
                raise ValidationError("同组有其他明细错误，请一并核对。")
            if any(row.params != group[0].params for row in group):
                raise ValidationError("同组各行的任用工号、生效区间和更正依据须一致。")
            if len({row.item["item_code"] for row in group}) != len(group):
                raise ValidationError("同一工资标准组的工资项目编码须唯一。")
            employee_no = group[0].params["employee_no"]
            job = employments.get(employee_no)
            if job is None:
                raise ValidationError("未找到此全历史任用工号对应的已确认任用。")
            _update_group(group, employee_id=job.employee_id, employment_id=job.pk)
            prepared = _prepare_wage_standard(
                employee_id=job.employee_id, employment_id=job.pk, source_line_key=key,
                items=[row.item for row in group],
                **{field: value for field, value in group[0].params.items() if field != "employee_no"}, **scope,
            )
            if prepared.values["corrects_draft_id"]:
                draft_ids.add(prepared.values["corrects_draft_id"])
            if prepared.existing is not None:
                _update_group(group, status="REUSE", **_record_result(prepared.existing))
                continue
            candidate = WageStandard(id=-group[0].result["line"], **prepared.values)
            candidate.employment = prepared.employment
            pending[job.employee_id].append((group, prepared, candidate))
        except ValidationError as error:
            _reject_group(group, error.messages)
    return pending


def _record_result(standard):
    return {"wage_standard_id": standard.pk, "version_no": standard.version_no, "status_code": standard.status_code}


def _candidate_end(candidate):
    employment_end = _end_of_employment(candidate.employment)
    if employment_end is None:
        return candidate.valid_to
    return min(employment_end, candidate.valid_to) if candidate.valid_to is not None else employment_end


def _confirmation_key(entry):
    group, _, candidate = entry
    start = candidate.valid_from.toordinal()
    # 先应用显式换版。同一前版如分成多个接续窗口，较晚切点先确认，保留较早切点的前版依据。
    return candidate.supersedes_id is None, -start if candidate.supersedes_id is not None else start, group[0].result["line"]


def _validate_groups(rows, scope, employments):
    draft_ids = set()
    pending = _prepared_groups(rows, scope, employments, draft_ids)
    allowed = []
    for employee_id, groups in pending.items():
        groups.sort(key=lambda entry: (entry[2].valid_from, entry[0][0].result["line"]))
        overlaps = set()
        for index, (_, _, first) in enumerate(groups):
            end = _candidate_end(first)
            for _, _, later in groups[index + 1:]:
                if end is not None and later.valid_from >= end:
                    break
                overlaps.update((first.pk, later.pk))
        confirmed = _confirmed_standards(employee_id)
        confirmation_order = 0
        for group, prepared, candidate in sorted(groups, key=_confirmation_key):
            try:
                if candidate.pk in overlaps:
                    raise ValidationError("本文件内同一员工的工资标准组生效区间重叠。")
                _check_wage_standard_windows(candidate, confirmed)
            except ValidationError as error:
                _reject_group(group, error.messages)
                continue
            confirmed.append(candidate)
            confirmation_order += 1
            _update_group(group, status="READY", status_code=RecordStatus.DRAFT, confirmation_order=confirmation_order)
            allowed.append((group, prepared))
    return allowed, draft_ids


def preflight_wage_import(*, source_record_key, source_version_key, workbook_data, source_reference=None):
    """只读验证每个工资标准组及其物理明细行。"""
    try:
        rows, scope, token = _prepare_file(source_record_key, source_version_key, source_reference, workbook_data)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    _, draft_ids = _validate_groups(rows, scope, _employment_by_number(rows))
    return _report(rows, token=draft_preview_token(token, draft_ids))


def commit_wage_import(*, source_record_key, source_version_key, workbook_data, preview_token, source_reference=None, actor_id=None):
    """按员工主键锁定后重验，登记全批标准草稿或复用原版。"""
    try:
        rows, scope, token = _prepare_file(source_record_key, source_version_key, source_reference, workbook_data)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    try:
        with transaction.atomic():
            employments = _employment_by_number(rows)
            employee_ids = {job.employee_id for job in employments.values()}
            list(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk").values_list("pk", flat=True))
            prepared_groups, draft_ids = _validate_groups(rows, scope, employments)
            token = draft_preview_token(token, draft_ids)
            if token != preview_token:
                return _report(file_error="文件、来源或所选工资草稿已变化，请重新预检。")
            report = _report(rows, token=token)
            if not report["ok"]:
                return report
            for group, prepared in prepared_groups:
                try:
                    standard = _save_prepared_wage_standard(prepared, actor_id=actor_id)
                except ValidationError as error:
                    raise _RejectedGroup(group, error.messages) from error
                except IntegrityError as error:
                    raise _RejectedGroup(group, ["工资标准来源或版本出现并发冲突，请重新预检。"]) from error
                _update_group(group, **_record_result(standard))
            return _report(rows, token=token, committed=True)
    except _RejectedGroup as error:
        for row in rows:
            if row.result["status"] == "READY":
                for field in ("wage_standard_id", "version_no"):
                    row.result.pop(field, None)
        _reject_group(error.group, error.messages)
        return _report(rows)
