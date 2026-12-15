"""预检固定 XLSX 花名册，以原台账人员行批量办理首次入职。"""

import hmac
import json
import re
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
from hashlib import sha256
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.utils.crypto import salted_hmac
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation

from apps.hr.models import Assignment, EmployeeNumberChange, EmployeePrivate, Position, RecordStatus, RosterImportSource
from apps.hr.services.employee_profiles import CONTACT_LIMITS, _contacts, _identity, _lookup_key, update_employee_profile
from apps.hr.workbench_specs import PRIVATE_PROFILE
from apps.hr.services.employment import AssignmentDetails, hire_employee
from apps.hr.services.positions import validate_grade_level
from apps.hr.services.employee_numbers import occupied_numbers
from apps.hr.services.roster_upload import (
    EMPLOYMENT_LABELS, MAX_ROWS, UPLOAD_SOURCE, find_upload_sheet, managers_first, read_upload_rows, resolve_upload,
)
from apps.org.models import Department
from kit.workbook_import import MAX_PHYSICAL_ROWS, _cell_text, _nonblank, _open_workbook, _selected_sheet


ROSTER_IMPORT_SHEET = "首次入职"
ROSTER_IMPORT_COLUMNS = ("source_line_key", "full_name", "department_code", "position_code", "employment_type_code", "hired_on")
ROSTER_IMPORT_FILENAME = "mboss-roster-v1.xlsx"
CURRENT_TEMPLATE_FILENAME = "mboss-roster-v4.xlsx"
# 中文表头的顺序对应正式模板十三列。解析后仍按同一套任用事实计算原人员行摘要。
ROSTER_TITLES = ("原人员行标识", "姓名", "部门编码", "岗位编码", "用工类型", "入职日期",
                 "本人手机号", "家庭住址", "紧急联系人姓名", "紧急联系人手机号", "证件类型", "证件号码", "个人岗级")
_SOURCE_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")
_CATALOG_CODE = re.compile(r"[A-Za-z0-9_-]+")


class _RejectedRow(Exception):
    def __init__(self, result, messages):
        self.result = result
        self.messages = messages


def build_roster_import_template(*, with_profile=False, with_grade=False, chinese=False):
    """生成固定列的首次入职模板，保留独立预览使用的英文版。"""
    with_profile = with_profile or with_grade
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = ROSTER_IMPORT_SHEET
    columns = (*ROSTER_IMPORT_COLUMNS, *PRIVATE_PROFILE) if with_profile else ROSTER_IMPORT_COLUMNS
    if with_grade:
        columns = (*columns, "position_grade_level")
    sheet.append(ROSTER_TITLES[:len(columns)] if chinese else columns)
    sheet.freeze_panes = "A2"
    for header in sheet[1]:
        header.font = Font(bold=True)
    labels = ("原人员行标识", "姓名", "部门编码", "岗位编码", "用工类型", "入职日期",
              "本人手机号（11 位中国大陆手机号，文本）", "家庭住址", "紧急联系人姓名", "紧急联系人手机号（11 位中国大陆手机号，文本）", "证件类型（居民身份证用 CN_ID）", "证件号码")
    if not with_profile:
        labels = labels[:len(ROSTER_IMPORT_COLUMNS)]
    if with_grade:
        labels = (*labels, "个人任职岗级（选填整数，留空采用岗位默认值）")
    for header, label in zip(sheet[1], labels):
        header.comment = Comment(label, "MBOSS")
    for column in (cell.column_letter for cell in sheet[1]):
        dimension = sheet.column_dimensions[column]
        dimension.width = 28 if column in ("I", "J", "K") else 24
        dimension.number_format = "yyyy-mm-dd" if column == "F" else "@"
    options = EMPLOYMENT_LABELS if chinese else Assignment.EmploymentType.values
    types = DataValidation(type="list", formula1='"' + ",".join(options) + '"', showErrorMessage=True)
    types.errorTitle = "用工类型无效"
    types.error = "请从下拉列表中选择用工类型。"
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
    # 即使后面的岗位、类型或日期填错，经办人仍可按行号及本次填写的姓名定位。
    result["full_name"] = full_name
    department_code = _catalog_code(department, label="部门", maximum=64)
    position_code = _catalog_code(position, label="岗位", maximum=32)
    kind_code = EMPLOYMENT_LABELS.get(kind, kind.upper())
    if kind_code not in Assignment.EmploymentType.values:
        raise ValidationError("用工类型请选择正式员工、试用期、实习生或兼职。")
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
        "employment_type_code": kind_code,
        "hired_on": raw_date,
    }
    result.update(facts)
    return facts


def _read_profile(cells, values):
    """联系方式、证件走单人建档的校验。号码须为文本，避免 Excel 舍入或丢失前导零。"""
    profile = {key: value for key, value in zip(PRIVATE_PROFILE, values) if value}
    for key, cell in zip(PRIVATE_PROFILE, cells):
        if key in ("mobile", "emergency_contact_phone", "identity_number") and key in profile and not isinstance(cell.value, str):
            raise ValidationError("手机号和证件号请使用文本格式后重新填写。")
    digest = None
    if "identity_type_code" in profile or "identity_number" in profile:
        code, number, digest = _identity(profile.get("identity_type_code"), profile.get("identity_number"))
        profile.update(identity_type_code=code, identity_number=number)
    return profile, digest


def _read_workbook(workbook_data, *, with_profile):
    with _open_workbook(workbook_data) as (book, content):
        upload = find_upload_sheet(book)
        if upload:
            if (ROSTER_IMPORT_SHEET in book.sheetnames and book[ROSTER_IMPORT_SHEET].sheet_state == "visible"
                    and upload[0].title != ROSTER_IMPORT_SHEET):
                raise ValidationError("请将八列花名册与原首次入职模板分开上传，避免导入错误的工作表。")
            return read_upload_rows(*upload), sha256(content).hexdigest(), True
        if ROSTER_IMPORT_SHEET not in book.sheetnames:
            raise ValidationError("未识别到员工花名册，请核对八列中文表头，或使用原首次入职模板。")
        sheet = _selected_sheet(book, ROSTER_IMPORT_SHEET, 1)
        if sheet.sheet_state != "visible":
            raise ValidationError("请使用可见的首次入职模板工作表。")
        rows = enumerate(sheet.iter_rows(), 1)
        _, header = next(rows, (1, ()))
        columns = tuple(_cell_text(cell, 1, index).strip() for index, cell in enumerate(header, 1))
        expected = ROSTER_IMPORT_COLUMNS
        extended = (*expected, *PRIVATE_PROFILE)
        # 整组识别表头，防止插入列或混用语言后错位导入。旧模板继续用原编码解析。
        if columns and columns[0] == ROSTER_TITLES[0]:
            keys = dict(zip(ROSTER_TITLES, (*extended, "position_grade_level"), strict=True))
            try:
                columns = tuple(keys[title] if title else "" for title in columns)
            except KeyError:
                raise ValidationError("第 1 行表头须与 MBOSS 首次入职模板一致。") from None
        if with_profile and columns[:len(extended)] == extended:
            expected = extended
        private_columns = expected == extended
        has_grade = private_columns and columns[len(expected):len(expected)+1] == ("position_grade_level",)
        if has_grade:
            expected = (*expected, "position_grade_level")
        if columns[:len(expected)] != expected or any(columns[len(expected):]):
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
                if any(_nonblank(cell) for cell in cells[len(expected):]):
                    raise ValidationError("该行含模板列以外的内容，请只保留首次入职字段。")
                values = [_cell_text(cell, line, index).strip() for index, cell in enumerate(cells[:len(expected)], 1)]
                if cells and cells[0].value is not None and not isinstance(cells[0].value, str):
                    raise ValidationError("原人员行标识须使用文本单元格，以保留前导零。")
                values.extend([""] * (len(expected) - len(values)))
                n = len(ROSTER_IMPORT_COLUMNS)
                facts = _parse_hire(values[:n], result)
                if has_grade and values[-1]:
                    if not re.fullmatch(r"[+-]?[0-9]{1,10}", values[-1]):
                        raise ValidationError("个人任职岗级须为整数。")
                    facts["position_grade_level"] = validate_grade_level(int(values[-1]), "position_grade_level")
                if private_columns:
                    profile, identity_digest = _read_profile(cells[n:n+len(PRIVATE_PROFILE)], values[n:n+len(PRIVATE_PROFILE)])
                    if profile:
                        facts["profile"] = profile
                        facts["identity_digest"] = identity_digest
            except ValidationError as error:
                result.update(status="ERROR", messages=error.messages)
                facts = None
            parsed.append((result, facts))
        if not parsed:
            raise ValidationError("首次入职工作表没有可导入的记录。")
        return parsed, sha256(content).hexdigest(), False


def _report(parsed=(), *, token=None, file_error=None, committed=False):
    rows = [result for result, _ in parsed]
    ok = not file_error and bool(rows) and all(row["status"] != "ERROR" for row in rows)
    return {"ok": ok, "rows": rows, "preview_token": token if ok else None, "file_error": file_error, "committed": committed}


def _sha256(values):
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()


def _partial_token(token, parsed, pending, access):
    """将有错误时可提交的精确范围绑定到本次预检，不能由客户端自行删行或放宽校验。"""
    account = access.policy.current_user().pk if access else None
    # 原预检凭据已覆盖文件、台账来源及八列的预排工号、上级和暂不绑定选择。
    # 补充逐行结果、复用任用、实际部门岗位和上级身份，避免预检后范围扩大或缩小。
    states = [(row["line"], row["status"], row.get("employment_id")) for row, _ in parsed]
    hires = [(row["line"], digest, target.department_id, target.position_id, target.manager_employee_id,
              target.position_grade_level if isinstance(target.position_grade_level, int) else None)
             for row, _, target, digest in pending]
    snapshot = _sha256([token, account, states, hires])
    return salted_hmac("hr.roster.partial.v1", snapshot, algorithm="sha256").hexdigest()


def _catalog(parsed, *, lock, access):
    department_codes = {facts["department_code"].lower() for _, facts in parsed if facts is not None}
    position_codes = {facts["position_code"].lower() for _, facts in parsed if facts is not None}
    departments = defaultdict(list)
    department_rows = access.departments if access else Department.objects.all()
    for row in department_rows.alias(import_code=Lower("code")).filter(import_code__in=department_codes):
        departments[row.code.upper()].append(row)
    department_ids = [row.pk for matches in departments.values() for row in matches]
    positions = defaultdict(list)
    positions_in_scope = access.positions if access else Position.objects.all()
    rows = positions_in_scope.alias(import_code=Lower("code")).filter(department_id__in=department_ids, import_code__in=position_codes)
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
    # 部分导入也要核对原模板按岗位带出的默认岗级，提交时会重新锁定并读取岗位。
    grade = facts.get("position_grade_level", position[0].default_grade_level)
    return AssignmentDetails(department_id=department_id, position_id=position[0].pk,
                             employment_type_code=facts["employment_type_code"], position_grade_level=grade)


def _employment_result(employment):
    return {"employee_id": employment.employee_id, "employment_id": employment.pk, "employee_no": employment.employee_no}


def _hire_digest(source_key, line_key, facts):
    digest = _sha256(["roster-first-hire-v1", source_key, line_key, facts])
    if facts.get("profile"):
        # 低熵的手机号、地址等不能留可离线猜测的明文摘要。
        return hmac.new(_lookup_key(), ("roster-profile:"+digest).encode("ascii"), sha256).hexdigest()
    return digest


def _validate_rows(parsed, source_key, *, targets, lock_catalog=False, access=None):
    # 正式提交时先锁定任职目录，再核对来源和全历史工号。
    upload = source_key == UPLOAD_SOURCE
    if upload:
        numbers = [facts["employee_no"] for _, facts in parsed if facts]
        occupied = occupied_numbers(numbers)
    else:
        departments, positions = _catalog(parsed, lock=lock_catalog, access=access)
    counts = Counter(result["source_line_key"] for result, _ in parsed if result["source_line_key"] is not None)
    existing = {
        row.source_line_key: row
        for row in RosterImportSource.objects.filter(source_record_key=source_key, source_line_key__in=counts)
        .select_related("employment")
    }
    original_numbers = {}
    previous_managers = defaultdict(list)
    if upload and existing:
        # 首次入职的摘要保留原始工号，转正改号后可用空工号或现工号核对同一份资料。
        history = EmployeeNumberChange.objects.filter(
            employment_id__in=[prior.employment_id for prior in existing.values()]
        ).order_by("pk").values_list("employment_id", "previous_no")
        for employment_id, number in history:
            original_numbers.setdefault(employment_id, number)
        # 上级改过工号时，只允许使用同一任用的历史号码校验原摘要。
        manager_numbers = {f["manager_no"] for _, f in parsed if f and "manager_no" in f}
        for current, previous in EmployeeNumberChange.objects.filter(
            employment__employee_no__in=manager_numbers
        ).values_list("employment__employee_no", "previous_no"):
            previous_managers[current].append(previous)
    identity_counts = Counter(facts["identity_digest"] for _, facts in parsed if facts and facts.get("identity_digest"))
    registered = set(EmployeePrivate.objects.filter(identity_lookup_digest__in=identity_counts)
                     .values_list("identity_lookup_digest", flat=True))
    pending = []
    for result, facts in parsed:
        if facts is None or result.get("status") == "ERROR":
            continue
        line_key = result["source_line_key"]
        prior = existing.get(line_key)
        original = original_numbers.get(prior.employment_id) if prior else None
        source_facts = {**facts, "employee_no": original} if original else facts
        digest = _hire_digest(source_key, line_key, source_facts)
        try:
            if counts[line_key] > 1:
                if upload:
                    raise ValidationError("工号在本文件中重复，请核对。")
                raise ValidationError("同一原人员行标识在本文件中只能出现一次。")
            # 正式导入逐行核对目标部门及字段；比对历史摘要前，先验证原任用仍可查阅。
            if upload:
                target = targets[result["line"]]
            elif access or not prior:
                target = _assignment(facts, departments, positions)
            if access:
                fields = list(facts.get("profile", {}))
                if upload:
                    fields.extend(("employee_no", "job_title"))
                    if "manager_no" in facts:
                        fields.append("manager_employee_id")
                if "position_grade_level" in facts:
                    fields.append("position_grade_level")
                readable_target = access.require_target(target.department_id, fields)
                if prior is not None:
                    readable_target = access.require_prior(prior, fields)
            if upload and not prior and facts["employee_no"].casefold() in occupied:
                raise ValidationError("工号已在任用历史中使用，请核对原档案。离职员工请办理再入职。")
            identity = facts.get("identity_digest")
            if identity and identity_counts[identity] > 1:
                raise ValidationError("同一证件在工作簿中出现多次。")
            if prior is not None:
                if prior.employment.status_code == RecordStatus.VOID:
                    if upload:
                        raise ValidationError("该工号对应的入职已撤销，不能重复使用。")
                    raise ValidationError("原人员行对应的入职已撤销。如需重新建档，请使用新的原人员行标识。")
                if original and facts["employee_no"] != prior.employment.employee_no:
                    raise ValidationError("该工号已变更，请核对员工档案后改填当前工号。")
                if digest != prior.payload_sha256 and not any(
                    _hire_digest(source_key, line_key, {**source_facts, "manager_no": old}) == prior.payload_sha256
                    for old in previous_managers.get(facts.get("manager_no"), ())
                ):
                    if result.get("manager_skipped"):
                        raise ValidationError("该员工已导入且资料不一致。暂不绑定不会更改原档案，请在「编辑档案」核对直属上级。")
                    if upload:
                        raise ValidationError("工号已导入且资料不一致，请核对原档案，不能覆盖。")
                    raise ValidationError("该台账人员行已建立员工身份，事实不一致。请核对原任用并使用现有编辑或再入职流程。")
                result.update(status="REUSE", **_employment_result(prior.employment))
                if result.get("auto_number") and (not access or access.can_read_number(readable_target)):
                    result["suggested_employee_no"] = prior.employment.employee_no
                continue
            # 已按原摘要匹配的旧台账行沿用原任用。新行与手工录入校验相同。
            _contacts({key: value for key, value in facts.get("profile", {}).items() if key in CONTACT_LIMITS})
            if identity and identity in registered:
                raise ValidationError("该行不能办理首次入职，请核对原员工档案。")
            result.update(status="READY")
            if result.get("auto_number") and (not access or access.can_read_number(readable_target)):
                result["suggested_employee_no"] = facts["employee_no"]
            pending.append((result, facts, target, digest))
        except ValidationError as error:
            result.update(status="ERROR", messages=error.messages)
    return managers_first(pending) if upload else pending


def _prepare_import(source_record_key, workbook_data, *, access, lock=False, skip_manager_lines=()):
    if (not isinstance(skip_manager_lines, (list, tuple)) or len(skip_manager_lines) > MAX_ROWS
            or any(type(line) is not int or line < 2 for line in skip_manager_lines)
            or len(set(skip_manager_lines)) != len(skip_manager_lines)):
        raise ValidationError("请按 Excel 行号逐人确认暂不绑定的直属上级。")
    parsed, file_digest, upload = _read_workbook(workbook_data, with_profile=access is not None)
    if upload:
        targets, snapshot = resolve_upload(parsed, access, lock=lock, skip_manager_lines=set(skip_manager_lines))
        return parsed, UPLOAD_SOURCE, _sha256([UPLOAD_SOURCE, file_digest, snapshot]), targets
    if skip_manager_lines:
        raise ValidationError("只有八列花名册可以选择暂不绑定直属上级。")
    if not source_record_key:
        raise ValidationError("这是原首次入职模板，请选择「原模板导入」并填写来源台账标识。")
    source_key = _source_key(source_record_key, label="原台账标识", maximum=128)
    return parsed, source_key, _sha256(["roster-import-preview-v1", source_key, file_digest]), {}


def preflight_roster_import(*, source_record_key, workbook_data, access=None, skip_manager_lines=()):
    """只读核对固定工作表、稳定原人员行和当前部门岗位。"""
    try:
        parsed, source_key, token, targets = _prepare_import(
            source_record_key, workbook_data, access=access, skip_manager_lines=skip_manager_lines,
        )
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    pending = _validate_rows(parsed, source_key, targets=targets, access=access)
    report = _report(parsed, token=token)
    if not report["ok"] and pending:
        report["partial_token"] = _partial_token(token, parsed, pending, access)
    return report


def _register_hire(result, facts, assignment, digest, *, source_key, actor_id):
    employment = hire_employee(
        full_name=facts["full_name"], hired_on=date.fromisoformat(facts["hired_on"]), assignment=assignment, actor_id=actor_id,
        employee_no=facts.get("employee_no"), allow_provided_number=source_key == UPLOAD_SOURCE,
    )
    profile = facts.get("profile", {})
    if profile:
        contacts = {key: profile.get(key) for key in CONTACT_LIMITS} if CONTACT_LIMITS.keys() & profile.keys() else None
        update_employee_profile(employee_id=employment.employee_id, contacts=contacts, identity_type_code=profile.get("identity_type_code"),
                                identity_number=profile.get("identity_number"), actor_id=actor_id)
    RosterImportSource.objects.create(
        source_record_key=source_key, source_line_key=result["source_line_key"], payload_sha256=digest,
        first_row_number=result["line"], employment=employment, created_by_id=actor_id, updated_by_id=actor_id,
    )
    return employment


def commit_roster_import(*, source_record_key, workbook_data, preview_token, actor_id=None, access=None,
                         skip_manager_lines=(), allow_partial=False):
    """默认全表通过才提交。显式确认部分导入时仅写入重验一致的通过行，写入异常整批回滚。"""
    try:
        with transaction.atomic():
            if not isinstance(allow_partial, bool):
                raise ValidationError("请重新预检并确认导入范围。")
            parsed, source_key, token, targets = _prepare_import(
                source_record_key, workbook_data, access=access, lock=True, skip_manager_lines=skip_manager_lines,
            )
            if not allow_partial and token != preview_token:
                return _report(file_error="文件、工号或任职匹配结果已变化，请重新预检并核对。")
            pending = _validate_rows(parsed, source_key, targets=targets, lock_catalog=True, access=access)
            report = _report(parsed, token=token)
            if allow_partial:
                if (report["ok"] or not pending or not isinstance(preview_token, str) or not preview_token.isascii()
                        or not hmac.compare_digest(preview_token, _partial_token(token, parsed, pending, access))):
                    return _report(file_error="文件或可导入的人员已变化，请重新预检并核对。")
            elif not report["ok"]:
                return report
            created = {}
            for result, facts, assignment, digest in pending:
                try:
                    if "manager_no" in facts and assignment.manager_employee_id is None:
                        manager_id = created.get(facts["manager_no"])
                        if not manager_id:
                            raise ValidationError("直属上级不在当前可见的在职花名册，请重新核对。")
                        assignment = replace(assignment, manager_employee_id=manager_id)
                    employment = _register_hire(result, facts, assignment, digest, source_key=source_key, actor_id=actor_id)
                    created[employment.employee_no] = employment.employee_id
                except ValidationError as error:
                    raise _RejectedRow(result, error.messages) from error
                except IntegrityError as error:
                    raise _RejectedRow(result, ["当前来源或工号发生并发冲突，请重新预检。"]) from error
                result.update(**_employment_result(employment))
            return _report(parsed, token=token, committed=True)
    except ValidationError as error:
        return _report(file_error=" ".join(error.messages))
    except _RejectedRow as error:
        for result, _ in parsed:
            if result["status"] == "READY":
                for field in ("employee_id", "employment_id", "employee_no"):
                    result.pop(field, None)
        error.result.update(status="ERROR", messages=error.messages)
        return _report(parsed)
