"""预检固定 XLSX 花名册，以原台账人员行批量办理首次入职。"""

import json
import re
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation

from apps.hr.models import Assignment, Position, RosterImportSource
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.org.models import Department
from kit.workbook_import import MAX_PHYSICAL_ROWS, _cell_text, _nonblank, _open_workbook, _selected_sheet


ROSTER_IMPORT_SHEET = "首次入职"
ROSTER_IMPORT_COLUMNS = ("source_line_key", "full_name", "department_code", "position_code", "employment_type_code", "hired_on")
ROSTER_IMPORT_FILENAME = "mboss-roster-v1.xlsx"
MAX_ROWS = 200
_SOURCE_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")
_CATALOG_CODE = re.compile(r"[A-Za-z0-9_-]+")


class _RejectedRow(Exception):
    def __init__(self, result, messages):
        self.result = result
        self.messages = messages


def build_roster_import_template():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = ROSTER_IMPORT_SHEET
    sheet.append(ROSTER_IMPORT_COLUMNS)
    sheet.freeze_panes = "A2"
    for header in sheet[1]:
        header.font = Font(bold=True)
    for column, width in zip("ABCDEF", (24, 24, 24, 24, 24, 16), strict=True):
        dimension = sheet.column_dimensions[column]
        dimension.width = width
        dimension.number_format = "yyyy-mm-dd" if column == "F" else "@"
    types = DataValidation(type="list", formula1='"' + ",".join(Assignment.EmploymentType.values) + '"', showErrorMessage=True)
    types.add(f"E2:E{MAX_ROWS + 1}")
    sheet.add_data_validation(types)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _source_key(value, *, label, maximum):
    if not isinstance(value, str) or len(value.strip()) > maximum or not _SOURCE_KEY.fullmatch(value.strip()):
        raise ValidationError(f"{label}须为不超过 {maximum} 字的稳定编码，以字母或数字开头，可用 . _ : / -。")
    return value.strip().upper()


def _catalog_code(value, *, label, maximum):
    if len(value) > maximum or not _CATALOG_CODE.fullmatch(value):
        raise ValidationError(f"请填写有效的{label}编码。")
    return value.upper()


def _parse_hire(values, result):
    line_key, full_name, department, position, kind, raw_date = values
    result["source_line_key"] = _source_key(line_key, label="原人员行标识", maximum=64)
    if not full_name or len(full_name) > 64 or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in full_name):
        raise ValidationError("请填写不超过 64 字的员工姓名。")
    department_code = _catalog_code(department, label="部门", maximum=64)
    position_code = _catalog_code(position, label="岗位", maximum=32)
    if kind.upper() not in Assignment.EmploymentType.values:
        raise ValidationError("请选择模板中已有的用工类型编码。")
    try:
        hired_on = date.fromisoformat(raw_date)
    except ValueError:
        hired_on = None
    if hired_on is None or hired_on.isoformat() != raw_date:
        raise ValidationError("请填写 YYYY-MM-DD 文本或 Excel 日期单元格。")
    facts = {
        "full_name": full_name,
        "department_code": department_code,
        "position_code": position_code,
        "employment_type_code": kind.upper(),
        "hired_on": raw_date,
    }
    result.update(facts)
    return facts


def _read_workbook(workbook_data):
    with _open_workbook(workbook_data) as (book, content):
        sheet = _selected_sheet(book, ROSTER_IMPORT_SHEET, 1)
        if sheet.sheet_state != "visible":
            raise ValidationError("请使用可见的首次入职模板工作表。")
        rows = enumerate(sheet.iter_rows(), 1)
        _, header = next(rows, (1, ()))
        columns = tuple(_cell_text(cell, 1, index).strip() for index, cell in enumerate(header, 1))
        if columns[:len(ROSTER_IMPORT_COLUMNS)] != ROSTER_IMPORT_COLUMNS or any(columns[len(ROSTER_IMPORT_COLUMNS):]):
            raise ValidationError("第 1 行表头须与 MBOSS 首次入职模板一致。")

        parsed = []
        for line, cells in rows:
            if line > MAX_PHYSICAL_ROWS + 1:
                raise ValidationError(f"表头后最多检查 {MAX_PHYSICAL_ROWS} 个物理行，请拆分工作表。")
            if not any(_nonblank(cell) for cell in cells):
                continue
            if len(parsed) >= MAX_ROWS:
                raise ValidationError(f"每批最多导入 {MAX_ROWS} 条，请拆分工作表。")
            result = {"line": line, "source_line_key": None, "messages": []}
            try:
                if any(_nonblank(cell) for cell in cells[len(ROSTER_IMPORT_COLUMNS):]):
                    raise ValidationError("该行含模板列以外的内容，请只保留首次入职字段。")
                values = [_cell_text(cell, line, index).strip() for index, cell in enumerate(cells[:len(ROSTER_IMPORT_COLUMNS)], 1)]
                if cells and cells[0].value is not None and not isinstance(cells[0].value, str):
                    raise ValidationError("原人员行标识须使用文本单元格，以保留前导零。")
                values.extend([""] * (len(ROSTER_IMPORT_COLUMNS) - len(values)))
                facts = _parse_hire(values, result)
            except ValidationError as error:
                result.update(status="ERROR", messages=error.messages)
                facts = None
            parsed.append((result, facts))
        if not parsed:
            raise ValidationError("首次入职工作表没有可导入的记录。")
        return parsed, sha256(content).hexdigest()


def _report(parsed=(), *, token=None, file_error=None, committed=False):
    rows = [result for result, _ in parsed]
    ok = not file_error and bool(rows) and all(row["status"] != "ERROR" for row in rows)
    return {"ok": ok, "rows": rows, "preview_token": token if ok else None, "file_error": file_error, "committed": committed}


def _sha256(values):
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()


def _catalog(parsed, *, lock):
    department_codes = {facts["department_code"].lower() for _, facts in parsed if facts is not None}
    position_codes = {facts["position_code"].lower() for _, facts in parsed if facts is not None}
    departments = defaultdict(list)
    for row in Department.objects.alias(import_code=Lower("code")).filter(import_code__in=department_codes):
        departments[row.code.upper()].append(row)
    department_ids = [row.pk for matches in departments.values() for row in matches]
    positions = defaultdict(list)
    rows = Position.objects.alias(import_code=Lower("code")).filter(department_id__in=department_ids, import_code__in=position_codes)
    if lock:
        rows = rows.select_for_update()
    for row in rows.order_by("pk"):
        positions[(row.department_id, row.code.upper())].append(row)
    return departments, positions


def _assignment(facts, departments, positions):
    department = departments.get(facts["department_code"], [])
    if len(department) != 1 or not department[0].is_active:
        raise ValidationError("请选择部门目录中唯一且启用的部门编码。")
    department_id = department[0].pk
    position = positions.get((department_id, facts["position_code"]), [])
    if len(position) != 1 or not position[0].is_active:
        raise ValidationError("请选择该部门下唯一且启用的岗位编码。")
    return AssignmentDetails(department_id=department_id, position_id=position[0].pk, employment_type_code=facts["employment_type_code"])


def _employment_result(employment):
    return {"employee_id": employment.employee_id, "employment_id": employment.pk, "employee_no": employment.employee_no}


def _validate_rows(parsed, source_key, *, lock_catalog=False):
    # 按主键锁定岗位后读取来源，沿用常规入职的岗位取号锁。
    departments, positions = _catalog(parsed, lock=lock_catalog)
    counts = Counter(result["source_line_key"] for result, _ in parsed if result["source_line_key"] is not None)
    existing = {
        row.source_line_key: row
        for row in RosterImportSource.objects.filter(source_record_key=source_key, source_line_key__in=counts)
        .select_related("employment")
    }
    pending = []
    for result, facts in parsed:
        if facts is None:
            continue
        line_key = result["source_line_key"]
        digest = _sha256(["roster-first-hire-v1", source_key, line_key, facts])
        prior = existing.get(line_key)
        try:
            if counts[line_key] > 1:
                raise ValidationError("同一原人员行标识在本文件中只能出现一次。")
            if prior is not None:
                if digest != prior.payload_sha256:
                    raise ValidationError("该台账人员行已建立员工身份，事实不一致。请核对原任用并使用现有编辑或再入职流程。")
                result.update(status="REUSE", **_employment_result(prior.employment))
                continue
            assignment = _assignment(facts, departments, positions)
            result.update(status="READY")
            pending.append((result, facts, assignment, digest))
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
    return pending


def _prepare_import(source_record_key, workbook_data):
    source_key = _source_key(source_record_key, label="原台账标识", maximum=128)
    parsed, file_digest = _read_workbook(workbook_data)
    return parsed, source_key, _sha256(["roster-import-preview-v1", source_key, file_digest])


def preflight_roster_import(*, source_record_key, workbook_data):
    """只读核对固定工作表、稳定原人员行和当前部门岗位。"""
    try:
        parsed, source_key, token = _prepare_import(source_record_key, workbook_data)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    _validate_rows(parsed, source_key)
    return _report(parsed, token=token)


def _register_hire(result, facts, assignment, digest, *, source_key, actor_id):
    employment = hire_employee(
        full_name=facts["full_name"], hired_on=date.fromisoformat(facts["hired_on"]), assignment=assignment, actor_id=actor_id,
    )
    RosterImportSource.objects.create(
        source_record_key=source_key, source_line_key=result["source_line_key"], payload_sha256=digest,
        first_row_number=result["line"], employment=employment, created_by_id=actor_id, updated_by_id=actor_id,
    )
    return employment


def commit_roster_import(*, source_record_key, workbook_data, preview_token, actor_id=None):
    """重验后原子办理首次入职，原台账同一人员行精确重放。"""
    try:
        parsed, source_key, token = _prepare_import(source_record_key, workbook_data)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    if token != preview_token:
        return _report(file_error="导入文件或原台账标识已变化，请重新预检。")
    try:
        with transaction.atomic():
            pending = _validate_rows(parsed, source_key, lock_catalog=True)
            report = _report(parsed, token=token)
            if not report["ok"]:
                return report
            for result, facts, assignment, digest in pending:
                try:
                    employment = _register_hire(result, facts, assignment, digest, source_key=source_key, actor_id=actor_id)
                except ValidationError as error:
                    raise _RejectedRow(result, error.messages) from error
                except IntegrityError as error:
                    raise _RejectedRow(result, ["当前来源或工号发生并发冲突，请重新预检。"]) from error
                result.update(**_employment_result(employment))
            return _report(parsed, token=token, committed=True)
    except _RejectedRow as error:
        for result, _ in parsed:
            if result["status"] == "READY":
                for field in ("employee_id", "employment_id", "employee_no"):
                    result.pop(field, None)
        error.result.update(status="ERROR", messages=error.messages)
        return _report(parsed)
